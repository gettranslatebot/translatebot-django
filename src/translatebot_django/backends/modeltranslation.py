"""Backend for django-modeltranslation model field translation."""

from collections import defaultdict

from django.apps import apps
from django.db import transaction
from django.db.models import F, FileField, Q, SlugField
from django.utils.text import slugify


def _q_has_content(field):
    """Q clause matching rows where the column is non-null and non-empty."""
    return Q(**{f"{field}__isnull": False}) & ~Q(**{f"{field}__exact": ""})


def _q_is_empty(field):
    """Q clause matching rows where the column is null or empty."""
    return Q(**{f"{field}__isnull": True}) | Q(**{f"{field}__exact": ""})


class ModeltranslationBackend:
    """Backend for translating django-modeltranslation model fields."""

    def __init__(self, target_lang):
        """
        Initialize the modeltranslation backend.

        Args:
            target_lang: Target language code (e.g., 'de', 'nl', 'fr')
        """
        from modeltranslation import settings as mt_settings
        from modeltranslation.translator import translator
        from modeltranslation.utils import build_localized_fieldname

        self.translator = translator
        self.target_lang = target_lang
        self.default_lang = mt_settings.DEFAULT_LANGUAGE
        # Use modeltranslation's own (import-time) language list: these are
        # the languages it actually created columns for. Reading Django
        # settings live could diverge from that and reference columns that
        # don't exist.
        self.available_langs = list(mt_settings.AVAILABLE_LANGUAGES)
        # Maps e.g. ('title', 'en-gb') -> 'title_en_gb'; a raw f-string
        # would produce invalid lookups for hyphenated language codes.
        self._localized_fieldname = build_localized_fieldname

    def get_all_registered_models(self):
        """
        Get all models registered with modeltranslation.

        Returns:
            list: List of Django model classes
        """
        return list(self.translator.get_registered_models())

    def get_translatable_fields(self, model):
        """
        Get translatable field names for a model.

        Args:
            model: Django model class

        Returns:
            tuple: Field names registered for translation
        """
        opts = self.translator.get_options_for_model(model)
        return opts.fields if opts else ()

    def get_target_field_name(self, field_name):
        """
        Convert a field name to its target language field name.

        Args:
            field_name: Original field name (e.g., 'title')

        Returns:
            str: Target language field name (e.g., 'title_nl')
        """
        return self._localized_fieldname(field_name, self.target_lang)

    def normalize_translation(self, model, field_name, translation, source_text):
        """
        Make a provider's translation valid for the field it is written to.

        Providers translate a slug as prose ("moja-kuca" -> "my house"), so
        a SlugField's translation is slugified again and cut to the field's
        max_length at a word boundary.

        Args:
            model: Django model class
            field_name: Source field name (e.g., 'slug')
            translation: Translated text returned by the provider
            source_text: Text the translation was made from

        Returns:
            str: Translation to store in the target field
        """
        field = model._meta.get_field(field_name)
        if not isinstance(field, SlugField):
            return translation

        slug = slugify(translation, allow_unicode=field.allow_unicode)
        max_length = field.max_length
        if max_length and len(slug) > max_length:
            # Cut at a word boundary rather than mid-word ("…-by-t")
            cut_mid_word = slug[max_length] != "-"
            slug = slug[:max_length]
            if cut_mid_word and "-" in slug:
                slug = slug.rsplit("-", 1)[0]
            slug = slug.rstrip("-_")
        # Nothing sluggable survives when e.g. a non-Latin translation meets
        # an ASCII-only SlugField; the source slug is at least a valid one.
        return slug or source_text

    def parse_model_names(self, model_names):
        """
        Parse model name strings into model classes.

        Args:
            model_names: List of model name strings (e.g., ['Article', 'blog.Product'])
                        or empty list [] to indicate all models should be used

        Returns:
            list: List of Django model classes, or None if empty list provided

        Raises:
            ValueError: If a model cannot be found
        """
        if not model_names:
            # Empty list or None means translate all models
            return None

        registered_models = self.get_all_registered_models()
        parsed_models = []

        for model_name in model_names:
            # Support both "Article" and "app.Article" formats
            if "." in model_name:
                try:
                    model_cls = apps.get_model(model_name)
                except LookupError as e:
                    raise ValueError(
                        f"Model '{model_name}' not found. "
                        f"Use format 'app_label.ModelName'"
                    ) from e
            else:
                # Try to find by model name alone in registered models
                model_cls = None
                for registered_model in registered_models:
                    if registered_model.__name__ == model_name:
                        model_cls = registered_model
                        break

                if model_cls is None:
                    raise ValueError(
                        f"Model '{model_name}' not found in registered "
                        f"modeltranslation models. Available models: "
                        f"{', '.join(m.__name__ for m in registered_models)}"
                    )

            # Check if model is registered with modeltranslation
            if model_cls not in registered_models:
                raise ValueError(
                    f"Model '{model_name}' is not registered with modeltranslation"
                )

            parsed_models.append(model_cls)

        return parsed_models

    def _plain_queryset(self, model):
        """
        Queryset with modeltranslation's lookup rewriting disabled, so
        original-column conditions aren't redirected to the active
        language. A custom manager may return a plain QuerySet without
        ``rewrite``; that needs no disabling.
        """
        queryset = model.objects.all()
        if hasattr(queryset, "rewrite"):
            queryset = queryset.rewrite(False)
        return queryset

    def _models(self, model_list):
        """
        The models to process (None = all registered models), deduped in
        order: duplicate --models arguments (e.g. "Article tests.Article")
        resolve to the same class and would otherwise be processed twice.
        """
        return list(dict.fromkeys(model_list or self.get_all_registered_models()))

    def _text_fields(self, model):
        """
        Registered fields whose columns hold translatable text. A
        FileField/ImageField column holds a raw path string; shipping one
        to a translation provider would write prose into file columns.
        """
        return [
            field_name
            for field_name in self.get_translatable_fields(model)
            if not isinstance(model._meta.get_field(field_name), FileField)
        ]

    def find_unsynced_fields(self, model_list=None):
        """
        Find fields with rows whose default-language text may be skipped.

        modeltranslation leaves the original column undetermined once a
        field is registered (on save it receives the active language's
        value), so it is never used as a translation source. A row whose
        default-language column is empty while its original column holds
        text that no language column has was never saved through
        modeltranslation: it predates it, or was written by
        ``queryset.update()`` or an import. That text is likely the
        default-language value, and is skipped.

        Args:
            model_list: List of model classes to check (None = all registered models)

        Returns:
            list: ``(model, field_name, row_count)`` tuples
        """
        unsynced = []
        for model in self._models(model_list):
            for field_name in self._text_fields(model):
                count = (
                    self._plain_queryset(model)
                    .filter(self._q_unsynced(field_name))
                    .count()
                )
                if count:
                    unsynced.append((model, field_name, count))
        return unsynced

    def _q_unsynced(self, field_name):
        """
        Q clause matching rows reported by ``find_unsynced_fields``: an
        empty default-language column, and text in the original column
        that no language column has.
        """
        q_unsynced = _q_has_content(field_name) & _q_is_empty(
            self._localized_fieldname(field_name, self.default_lang)
        )
        for lang in self.available_langs:
            if lang != self.default_lang:
                lang_field = self._localized_fieldname(field_name, lang)
                q_unsynced &= ~Q(**{field_name: F(lang_field)})
        return q_unsynced

    def gather_translatable_content(self, model_list=None, only_empty=True):
        """
        Gather all model field content that needs translation.

        The default language is the preferred source — the other languages'
        columns may themselves be machine translations. Only the
        ``<field>_<lang>`` columns are read; the original column is
        undetermined (see ``find_unsynced_fields``).

        Args:
            model_list: List of model classes to process (None = all registered models)
            only_empty: If True, only gather fields with empty target language
                values. Default-language values are never overwritten: they
                are the source text, and the other languages may themselves
                be machine translations of them.

        Returns:
            list: List of dicts with keys:
                - model: Model class
                - instance: Model instance
                - field: Source field name
                - target_field: Target language field name
                - source_text: Text to translate
                - source_lang: Language code of the source text
        """
        source_langs = [
            lang for lang in self.available_langs if lang != self.target_lang
        ]
        if not source_langs:
            return []
        # Nothing guarantees the default language is listed first in
        # AVAILABLE_LANGUAGES, so order it first explicitly.
        if self.default_lang in source_langs:
            source_langs.remove(self.default_lang)
            source_langs.insert(0, self.default_lang)

        translatable_items = []

        for model in self._models(model_list):
            for field_name in self._text_fields(model):
                target_field = self.get_target_field_name(field_name)
                lang_fields = [
                    self._localized_fieldname(field_name, lang) for lang in source_langs
                ]

                # Build OR query: at least one source language field must
                # have content
                q_content = Q()
                for lang_field in lang_fields:
                    q_content |= _q_has_content(lang_field)

                # Narrow the query to the columns actually read
                queryset = self._plain_queryset(model).only(target_field, *lang_fields)
                queryset = queryset.filter(q_content)

                if only_empty or self.target_lang == self.default_lang:
                    # Only translate where target field is empty or null
                    queryset = queryset.filter(_q_is_empty(target_field))

                if self.target_lang == self.default_lang:
                    # An unsynced row's default-language text is likely in
                    # its original column: a translation would hide it
                    # (and the warning) for good.
                    queryset = queryset.exclude(self._q_unsynced(field_name))

                for instance in queryset:
                    # Get source text from the first populated language
                    # field, default language first.
                    source_text = None
                    source_lang = None
                    for lang, lang_field in zip(source_langs, lang_fields, strict=True):
                        text = getattr(instance, lang_field, None)
                        if text:  # Found a populated source field
                            source_text = text
                            source_lang = lang
                            break

                    if source_text:
                        translatable_items.append(
                            {
                                "model": model,
                                "instance": instance,
                                "field": field_name,
                                "target_field": target_field,
                                "source_text": str(source_text),
                                "source_lang": source_lang,
                            }
                        )

        return translatable_items

    def apply_translations(self, translation_items, dry_run=False):
        """
        Apply translations to model instances.

        Args:
            translation_items: List of dicts with keys:
                - instance: Model instance
                - target_field: Target field name
                - translation: Translated text
            dry_run: If True, don't actually save to database

        Returns:
            int: Number of distinct model fields updated (duplicate items
            for the same row and field count once)
        """
        if dry_run:
            # Report what a real run would write: duplicate items for the
            # same row and field collapse into a single update.
            return len(
                {
                    (
                        item["instance"].__class__,
                        getattr(item["instance"], "pk", None),
                        item["target_field"],
                    )
                    for item in translation_items
                }
            )

        # The same DB row appears as a separate instance per translated field
        # (gather_translatable_content runs one queryset per field), so first
        # consolidate onto one canonical instance per (model, pk). Passing
        # duplicate pks to bulk_update would let one copy's stale loaded
        # values overwrite another copy's translation.
        by_model = defaultdict(dict)  # model -> pk -> (instance, target fields)
        for item in translation_items:
            instance = item["instance"]
            canonical, fields = by_model[instance.__class__].setdefault(
                instance.pk, (instance, set())
            )
            setattr(canonical, item["target_field"], item["translation"])
            fields.add(item["target_field"])

        updated_count = 0
        for model_cls, rows in by_model.items():
            # Group instances per written field: each bulk_update then
            # writes exactly one explicitly-set column, so no instance can
            # leak a stale loaded value into a field it wasn't translated
            # for (e.g. one already translated in an earlier batch).
            field_groups = defaultdict(list)  # field -> [instances]
            for canonical, fields in rows.values():
                updated_count += len(fields)
                for field in fields:
                    field_groups[field].append(canonical)

            with transaction.atomic():
                for field, instances in field_groups.items():
                    model_cls.objects.bulk_update(instances, [field])

        return updated_count

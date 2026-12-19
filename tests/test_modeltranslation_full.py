"""Full integration tests for modeltranslation with real database operations."""

import pytest

from tests.models import Article, Product
from translatebot_django.backends.modeltranslation import ModeltranslationBackend


@pytest.mark.django_db
class TestModeltranslationBackendWithDB:
    """Test modeltranslation backend with real database operations."""

    def test_backend_get_all_registered_models(self):
        """Test getting all registered models."""
        backend = ModeltranslationBackend(target_lang="nl")
        models = backend.get_all_registered_models()

        # Should include our registered models
        model_names = [m.__name__ for m in models]
        assert "Article" in model_names
        assert "Product" in model_names

    def test_backend_get_translatable_fields(self):
        """Test getting translatable fields for a model."""
        backend = ModeltranslationBackend(target_lang="nl")
        fields = backend.get_translatable_fields(Article)

        assert "title" in fields
        assert "content" in fields
        assert "description" in fields

    def test_backend_parse_model_names_simple(self):
        """Test parsing model names without app label."""
        backend = ModeltranslationBackend(target_lang="nl")
        models = backend.parse_model_names(["Article"])

        assert len(models) == 1
        assert models[0] == Article

    def test_backend_parse_model_names_with_app_label(self):
        """Test parsing model names with app label."""
        backend = ModeltranslationBackend(target_lang="nl")
        models = backend.parse_model_names(["tests.Article", "tests.Product"])

        assert len(models) == 2
        assert Article in models
        assert Product in models

    def test_backend_parse_model_names_not_registered(self, mocker):
        """Test parsing model name that's not registered with modeltranslation."""
        backend = ModeltranslationBackend(target_lang="nl")

        # Mock a model class that exists but isn't registered

        # Temporarily make it look like User isn't registered
        with pytest.raises(ValueError, match="not registered with modeltranslation"):
            backend.parse_model_names(["auth.User"])

    def test_backend_gather_translatable_content_with_data(self):
        """Test gathering translatable content from models."""
        backend = ModeltranslationBackend(target_lang="nl")

        # Create test data with explicit empty target fields
        Article.objects.create(
            title="English Title",
            title_nl="",
            content="English Content",
            content_nl="",
            description="English Description",
            description_nl="",
        )

        items = backend.gather_translatable_content(
            model_list=[Article], only_empty=True
        )

        assert len(items) > 0
        assert items[0]["model"] == Article
        assert items[0]["field"] in ["title", "content", "description"]
        assert items[0]["target_field"].endswith("_nl")

    def test_backend_gather_translatable_content_overwrite(self):
        """Test gathering content with overwrite (not only_empty)."""
        backend = ModeltranslationBackend(target_lang="nl")

        # Create article with existing Dutch translation
        Article.objects.create(
            title="English Title",
            title_nl="Dutch Title",
            content="English Content",
            content_nl="",  # Empty target field
        )

        # With only_empty=True, should not include title (already translated)
        items_empty = backend.gather_translatable_content(
            model_list=[Article], only_empty=True
        )

        # Check if content is in the items (should be, as it's empty)
        content_fields = [item["field"] for item in items_empty]
        assert "content" in content_fields

        # With only_empty=False, should include all fields
        items_all = backend.gather_translatable_content(
            model_list=[Article], only_empty=False
        )

        # Should have items for both title and content
        assert len(items_all) >= len(items_empty)

    def test_backend_apply_translations(self):
        """Test applying translations to model instances."""
        backend = ModeltranslationBackend(target_lang="nl")

        # Create test article
        article = Article.objects.create(
            title="English Title", content="English Content"
        )

        # Prepare translation items
        translation_items = [
            {
                "instance": article,
                "target_field": "title_nl",
                "translation": "Dutch Title",
            },
            {
                "instance": article,
                "target_field": "content_nl",
                "translation": "Dutch Content",
            },
        ]

        # Apply translations
        updated = backend.apply_translations(translation_items, dry_run=False)

        # The function counts translated fields
        assert updated == 2

        # Verify translations were applied
        article.refresh_from_db()
        assert article.title_nl == "Dutch Title"
        assert article.content_nl == "Dutch Content"

    def test_backend_apply_translations_dry_run(self):
        """Test dry run doesn't actually save."""
        backend = ModeltranslationBackend(target_lang="nl")

        # Create test article
        article = Article.objects.create(
            title="English Title", content="English Content"
        )

        # Prepare translation items
        translation_items = [
            {
                "instance": article,
                "target_field": "title_nl",
                "translation": "Dutch Title",
            }
        ]

        # Apply with dry_run=True
        updated = backend.apply_translations(translation_items, dry_run=True)

        assert updated == 1  # Returns count

        # Verify translations were NOT applied
        article.refresh_from_db()
        assert not article.title_nl  # Should still be empty

    def test_backend_gather_translatable_content_with_empty_source(self):
        """Test content skips fields with empty source text after getattr."""
        backend = ModeltranslationBackend(target_lang="nl")

        # Create article with a field that might be None or falsy
        # We'll use description which might be nullable
        Article.objects.create(
            title="Test",
            content="Content",
            # description is left as default (empty string or None)
        )

        # Try to gather content
        items = backend.gather_translatable_content(
            model_list=[Article], only_empty=True
        )

        # All items should have non-empty source_text
        assert all(item["source_text"] for item in items)

    def test_backend_gather_skips_instance_with_all_empty_source_fields(self, mocker):
        """Test that instances with no populated source fields are skipped."""
        backend = ModeltranslationBackend(target_lang="nl")

        # Create an article, then empty out every source language field in
        # memory
        article = Article.objects.create(title="tmp", content="tmp")
        for field in ("title", "content", "description"):
            for lang in ("en", "de"):
                setattr(article, f"{field}_{lang}", None)

        # Fake queryset that yields our empty article no matter how the
        # chain is composed, simulating a TOCTOU where data changed after
        # the queryset filter
        class FakeQuerySet:
            def rewrite(self, mode=True):
                return self

            def only(self, *fields):
                return self

            def filter(self, *args, **kwargs):
                return self

            def __iter__(self):
                return iter([article])

        mocker.patch.object(Article.objects, "all", return_value=FakeQuerySet())

        items = backend.gather_translatable_content(
            model_list=[Article], only_empty=False
        )
        assert len(items) == 0

    def test_backend_gather_handles_queryset_without_rewrite(self, mocker):
        """A custom manager may return a plain QuerySet without
        modeltranslation's rewrite(); gathering must still work."""
        backend = ModeltranslationBackend(target_lang="nl")

        article = Article.objects.create(
            title="Plain QS Title", content="Plain QS Content"
        )

        # Fake queryset lacking rewrite(), as returned by a custom manager
        # whose get_queryset() doesn't use MultilingualQuerySet
        class FakeQuerySet:
            def only(self, *fields):
                return self

            def filter(self, *args, **kwargs):
                return self

            def __iter__(self):
                return iter([article])

        mocker.patch.object(Article.objects, "all", return_value=FakeQuerySet())

        items = backend.gather_translatable_content(
            model_list=[Article], only_empty=False
        )

        source_texts = {item["source_text"] for item in items}
        assert "Plain QS Title" in source_texts
        assert "Plain QS Content" in source_texts

    def test_backend_original_column_only_rows_reported_not_gathered(self):
        """The original column is undetermined once a field is registered
        with modeltranslation, so text only there is never a source (#300).
        Such rows (predating modeltranslation) are reported per field
        instead, so the command can point to update_translation_fields."""
        backend = ModeltranslationBackend(target_lang="nl")

        legacy = Article.objects.create(title="Legacy Title", content="c")
        Article.objects.filter(pk=legacy.pk).update(title_en=None, title_de=None)
        Article.objects.create(title="Synced Title", content="c")

        items = backend.gather_translatable_content(
            model_list=[Article], only_empty=True
        )

        assert legacy.pk not in {
            i["instance"].pk for i in items if i["field"] == "title"
        }
        assert backend.find_unsynced_fields([Article]) == [(Article, "title", 1)]

    def test_backend_find_unsynced_fields_partly_legacy_rows(self):
        """A row written outside modeltranslation (e.g. an import via
        update()) can have other language columns filled while its
        default-language text is only in the original column. Rows saved
        through modeltranslation under another language hold that
        language's text there, and aren't reported."""
        from django.utils import translation

        backend = ModeltranslationBackend(target_lang="nl")

        imported = Article.objects.create(title="Pristine English", content="c")
        Article.objects.filter(pk=imported.pk).update(
            title_en=None, title_de="Maschinell"
        )
        with translation.override("nl"):
            Article.objects.create(title="Hallo wereld", content="c")

        assert backend.find_unsynced_fields([Article]) == [(Article, "title", 1)]

    def test_backend_target_default_language_skips_unsynced_rows(self):
        """Translating into the default language leaves unsynced rows'
        default-language column empty: their default-language text is
        likely in the original column, and a translation from another
        language would hide it (and the warning) for good."""
        backend = ModeltranslationBackend(target_lang="en")

        imported = Article.objects.create(title="Pristine English", content="c")
        Article.objects.filter(pk=imported.pk).update(
            title_en=None, title_de="Maschinell"
        )

        items = backend.gather_translatable_content(
            model_list=[Article], only_empty=True
        )

        assert not [i for i in items if i["field"] == "title"]

    def test_backend_find_unsynced_fields_none(self):
        """Rows saved through modeltranslation are never reported."""
        backend = ModeltranslationBackend(target_lang="nl")

        Article.objects.create(title="Synced Title", content="c")

        assert backend.find_unsynced_fields() == []

    def test_backend_gather_skips_file_fields_entirely(self):
        """Any FileField column holds a raw path string; none may ever be
        shipped to a translation provider (which would write prose into
        file columns), nor reported as unsynced."""
        from tests.models import Document

        backend = ModeltranslationBackend(target_lang="nl")

        doc = Document.objects.create(name="Manual", attachment="docs/manual.pdf")
        Document.objects.filter(pk=doc.pk).update(attachment_en=None)

        items = backend.gather_translatable_content(
            model_list=[Document], only_empty=True
        )

        fields = {item["field"] for item in items}
        assert "name" in fields
        assert "attachment" not in fields
        assert backend.find_unsynced_fields([Document]) == []

    def test_backend_target_default_language_saved_under_other_language(self):
        """Regression test for #300: a row saved while another language was
        active has that language's text in the original column. It must
        still be translated into the empty default-language column, and
        only that column is written."""
        from django.utils import translation

        backend = ModeltranslationBackend(target_lang="en")

        with translation.override("nl"):
            article = Article.objects.create(title="Hallo wereld", content="c")
        raw = Article.objects.rewrite(False).values("title", "title_en")
        assert raw.get(pk=article.pk) == {"title": "Hallo wereld", "title_en": None}

        items = backend.gather_translatable_content(
            model_list=[Article], only_empty=True
        )
        title_item = next(i for i in items if i["field"] == "title")
        assert title_item["source_text"] == "Hallo wereld"
        assert title_item["source_lang"] == "nl"

        backend.apply_translations(
            [{**title_item, "translation": "Hello world"}], dry_run=False
        )

        article.refresh_from_db()
        assert article.title_en == "Hello world"
        assert article.title_nl == "Hallo wereld"

    def test_backend_gather_dedupes_duplicate_models(self):
        """--models 'Article tests.Article' resolves to the same class twice;
        gather must not emit every item twice."""
        backend = ModeltranslationBackend(target_lang="nl")

        Article.objects.create(title="Hello", content="World")

        once = backend.gather_translatable_content(
            model_list=[Article], only_empty=True
        )
        twice = backend.gather_translatable_content(
            model_list=[Article, Article], only_empty=True
        )
        assert len(twice) == len(once)

    def test_backend_apply_dry_run_matches_real_run_on_duplicates(self):
        """Duplicate items for the same row and field collapse into one
        write, and the dry-run count reports the same number."""
        backend = ModeltranslationBackend(target_lang="nl")

        article = Article.objects.create(title="Hello", content="World")
        duplicated = [
            {"instance": article, "target_field": "title_nl", "translation": "Hallo"},
            {"instance": article, "target_field": "title_nl", "translation": "Hallo"},
        ]

        dry = backend.apply_translations(duplicated, dry_run=True)
        real = backend.apply_translations(duplicated, dry_run=False)
        assert dry == real == 1

    def test_backend_apply_translations_empty_real_run(self):
        """An empty item list is a no-op for a real run, not just dry-run."""
        backend = ModeltranslationBackend(target_lang="nl")
        assert backend.apply_translations([], dry_run=False) == 0

    def test_backend_overwrite_never_replaces_default_language(self):
        """--overwrite into the default language only fills empty columns:
        default-language text is the source, and re-translating it from
        (possibly machine-translated) other languages would degrade it."""
        from django.utils import translation

        backend = ModeltranslationBackend(target_lang="en")

        authored = Article.objects.create(title="Original English", content="c")
        Article.objects.filter(pk=authored.pk).update(title_de="Maschinell")
        with translation.override("de"):
            missing = Article.objects.create(title="Haus", content="c")

        items = backend.gather_translatable_content(
            model_list=[Article], only_empty=False
        )

        title_pks = {i["instance"].pk for i in items if i["field"] == "title"}
        assert title_pks == {missing.pk}

    def test_backend_original_column_not_used_as_default_language(self):
        """Regression test for #300: when the default-language column is
        empty, the original column (holding Dutch, the language active at
        save time) must not be sent as English text, nor copied into the
        English column."""
        from django.utils import translation

        backend = ModeltranslationBackend(target_lang="de")

        with translation.override("nl"):
            article = Article.objects.create(title="Hallo wereld", content="c")

        items = backend.gather_translatable_content(
            model_list=[Article], only_empty=True
        )
        title_item = next(i for i in items if i["field"] == "title")
        assert title_item["source_lang"] == "nl"

        backend.apply_translations(
            [{**title_item, "translation": "Hallo Welt"}], dry_run=False
        )

        article.refresh_from_db()
        assert article.title_de == "Hallo Welt"
        assert article.title_en is None

    def test_backend_default_language_preferred_regardless_of_lang_order(self):
        """The default language must be the preferred source even when it
        is not listed first in AVAILABLE_LANGUAGES (modeltranslation only
        requires it to be IN the list): other columns may themselves be
        machine translations."""
        backend = ModeltranslationBackend(target_lang="nl")
        # Simulate LANGUAGES listing the default ('en') after 'de'
        # (modeltranslation's list is frozen at import, so patch the
        # backend's copy)
        backend.available_langs = ["de", "en", "nl"]

        article = Article.objects.create(title="Original English", content="c")
        Article.objects.filter(pk=article.pk).update(title_de="Maschinell übersetzt")

        items = backend.gather_translatable_content(
            model_list=[Article], only_empty=True
        )

        title_items = [i for i in items if i["field"] == "title"]
        assert title_items[0]["source_text"] == "Original English"
        assert title_items[0]["source_lang"] == "en"

    def test_backend_apply_translations_multiple_fields_same_row(self):
        """Regression test for #251: gather returns a separate instance copy
        per field for the same row; applying them together must not let one
        copy's stale values clobber another copy's translation."""
        backend = ModeltranslationBackend(target_lang="nl")

        article = Article.objects.create(
            title="Hello", content="World", description="Desc"
        )

        items = backend.gather_translatable_content(
            model_list=[Article], only_empty=True
        )
        assert len(items) == 3

        translation_items = [
            {
                "instance": item["instance"],
                "target_field": item["target_field"],
                "translation": f"NL {item['source_text']}",
            }
            for item in items
        ]
        updated = backend.apply_translations(translation_items, dry_run=False)
        assert updated == 3

        article.refresh_from_db()
        assert article.title_nl == "NL Hello"
        assert article.content_nl == "NL World"
        assert article.description_nl == "NL Desc"

    def test_backend_apply_translations_preserves_other_rows_fields(self):
        """A bulk update for one row's fields must not write another row's
        stale values for fields it wasn't translated for (e.g. a field
        already translated in an earlier batch)."""
        backend = ModeltranslationBackend(target_lang="nl")

        a = Article.objects.create(title="A title", content="A content")
        b = Article.objects.create(title="B title", content="B content")

        # Instance copies as gather_translatable_content would produce them
        a_copy = Article.objects.get(pk=a.pk)
        b_copy = Article.objects.get(pk=b.pk)

        # Simulate an earlier batch having already translated a.content_nl
        Article.objects.filter(pk=a.pk).update(content_nl="Earlier translation")

        backend.apply_translations(
            [
                {
                    "instance": a_copy,
                    "target_field": "title_nl",
                    "translation": "NL A title",
                },
                {
                    "instance": b_copy,
                    "target_field": "content_nl",
                    "translation": "NL B content",
                },
            ],
            dry_run=False,
        )

        a.refresh_from_db()
        b.refresh_from_db()
        assert a.title_nl == "NL A title"
        assert a.content_nl == "Earlier translation"  # not clobbered
        assert b.content_nl == "NL B content"

    def test_backend_gather_skips_empty_first_source_lang(self):
        """Test that gather falls through to second source lang when first is empty."""
        # target_lang="nl", so source_langs = ["en", "de"]
        backend = ModeltranslationBackend(target_lang="nl")

        # Create article with en empty but de populated
        article = Article.objects.create(title="placeholder", content="placeholder")
        Article.objects.filter(pk=article.pk).update(
            title_en="",
            title_de="Deutscher Titel",
            title_nl="",
            content_en="",
            content_de="Deutscher Inhalt",
            content_nl="",
        )

        items = backend.gather_translatable_content(
            model_list=[Article], only_empty=True
        )

        # Should find items using the German source text
        source_texts = [item["source_text"] for item in items]
        assert "Deutscher Titel" in source_texts
        assert "Deutscher Inhalt" in source_texts

    def test_backend_normalize_translation_slugifies_slug_fields(self):
        """Providers translate a slug as prose; it must be stored as a slug
        again (issue #251)."""
        from tests.models import Page

        backend = ModeltranslationBackend(target_lang="nl")

        result = backend.normalize_translation(
            Page, "slug", "My Beautiful House", "moja-lijepa-kuca"
        )

        assert result == "my-beautiful-house"

    def test_backend_normalize_translation_leaves_other_fields_alone(self):
        """Only slug fields are rewritten."""
        from tests.models import Page

        backend = ModeltranslationBackend(target_lang="nl")

        result = backend.normalize_translation(
            Page, "title", "My Beautiful House", "Moja lijepa kuća"
        )

        assert result == "My Beautiful House"

    def test_backend_normalize_translation_truncates_slug_to_max_length(self):
        """A translation longer than the slug's max_length is cut, without
        leaving a dangling separator."""
        from tests.models import Page

        backend = ModeltranslationBackend(target_lang="nl")

        result = backend.normalize_translation(
            Page, "slug", "my beautiful little houses by the sea", "kuca"
        )

        # "my-beautiful-little-houses-by-the-sea"[:30] ends in "-", stripped
        assert result == "my-beautiful-little-houses-by"
        assert len(result) <= Page._meta.get_field("slug").max_length

    def test_backend_normalize_translation_truncates_slug_at_word_boundary(self):
        """A cut that lands mid-word drops the partial word; a single word
        longer than max_length can only be cut hard."""
        from tests.models import Page

        backend = ModeltranslationBackend(target_lang="nl")

        mid_word = backend.normalize_translation(
            Page, "slug", "my beautiful little house by the sea", "kuca"
        )
        one_word = backend.normalize_translation(Page, "slug", "a" * 40, "kuca")

        # [:30] would give "my-beautiful-little-house-by-t"
        assert mid_word == "my-beautiful-little-house-by"
        assert one_word == "a" * 30

    def test_backend_normalize_translation_respects_allow_unicode(self):
        """Non-ASCII characters survive only in allow_unicode slug fields."""
        from tests.models import Page

        backend = ModeltranslationBackend(target_lang="nl")

        ascii_slug = backend.normalize_translation(Page, "slug", "Schöne Küche", "x")
        unicode_slug = backend.normalize_translation(
            Page, "unicode_slug", "Schöne Küche", "x"
        )

        assert ascii_slug == "schone-kuche"
        assert unicode_slug == "schöne-küche"

    def test_backend_normalize_translation_falls_back_to_source_slug(self):
        """When nothing sluggable is left (non-Latin translation in an
        ASCII-only slug field), the source slug is kept over an empty value."""
        from tests.models import Page

        backend = ModeltranslationBackend(target_lang="nl")

        result = backend.normalize_translation(Page, "slug", "美しい家", "lijepa-kuca")

        assert result == "lijepa-kuca"

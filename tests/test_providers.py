"""Tests for translation providers."""

import builtins
import sys
from unittest.mock import MagicMock

import deepl
import pytest

from django.core.management.base import CommandError

from translatebot_django.providers import get_provider
from translatebot_django.providers.deepl import (
    DeepLProvider,
    _replace_placeholders_with_emails,
    _restore_email_placeholders,
    django_to_deepl_source,
    django_to_deepl_target,
)
from translatebot_django.providers.litellm import LiteLLMProvider

# --- Factory tests ---


def test_get_provider_default_is_litellm(settings, monkeypatch):
    """Default provider (no setting) returns LiteLLMProvider."""
    monkeypatch.setenv("TRANSLATEBOT_API_KEY", "test-key")
    if hasattr(settings, "TRANSLATEBOT_PROVIDER"):
        delattr(settings, "TRANSLATEBOT_PROVIDER")
    settings.TRANSLATEBOT_MODEL = "gpt-4o-mini"

    provider = get_provider("test-key")
    assert isinstance(provider, LiteLLMProvider)


def test_get_provider_explicit_litellm(settings):
    """Explicit litellm setting returns LiteLLMProvider."""
    settings.TRANSLATEBOT_PROVIDER = "litellm"
    settings.TRANSLATEBOT_MODEL = "gpt-4o-mini"

    provider = get_provider("test-key")
    assert isinstance(provider, LiteLLMProvider)


def test_get_provider_deepl(settings):
    """DeepL setting returns DeepLProvider."""
    settings.TRANSLATEBOT_PROVIDER = "deepl"

    provider = get_provider("test-key")
    assert isinstance(provider, DeepLProvider)


def test_get_provider_unknown_raises_error(settings):
    """Unknown provider name raises CommandError."""
    settings.TRANSLATEBOT_PROVIDER = "unknown_provider"

    with pytest.raises(CommandError, match="Unknown translation provider"):
        get_provider("test-key")


def test_get_provider_model_override(settings):
    """Passing model= to get_provider() uses it instead of TRANSLATEBOT_MODEL."""
    settings.TRANSLATEBOT_PROVIDER = "litellm"
    settings.TRANSLATEBOT_MODEL = "gpt-4o-mini"

    provider = get_provider("test-key", model="claude-3-5-sonnet-20241022")
    assert isinstance(provider, LiteLLMProvider)
    assert provider.name == "claude-3-5-sonnet-20241022"


def test_get_provider_model_deepl_raises_error(settings):
    """Passing model= when using DeepL raises CommandError."""
    settings.TRANSLATEBOT_PROVIDER = "deepl"

    with pytest.raises(CommandError, match="not supported for the DeepL provider"):
        get_provider("test-key", model="gpt-4o")


# --- LiteLLM provider property tests ---


def test_litellm_provider_name(settings):
    """LiteLLMProvider.name returns the model name."""
    settings.TRANSLATEBOT_MODEL = "claude-3-sonnet"

    provider = LiteLLMProvider(model="claude-3-sonnet", api_key="test-key")
    assert provider.name == "claude-3-sonnet"


def test_litellm_provider_supports_context():
    """LiteLLMProvider supports TRANSLATING.md context."""
    provider = LiteLLMProvider(model="gpt-4o-mini", api_key="test-key")
    assert provider.supports_context is True


# --- DeepL provider property tests ---


def test_deepl_provider_name():
    """DeepLProvider.name returns 'DeepL'."""
    provider = DeepLProvider(api_key="test-key")
    assert provider.name == "DeepL"


def test_deepl_provider_supports_context():
    """DeepLProvider does not support TRANSLATING.md context."""
    provider = DeepLProvider(api_key="test-key")
    assert provider.supports_context is False


# --- DeepL language code mapping tests ---


def test_deepl_lang_mapping_simple():
    """Simple language codes are uppercased."""
    assert django_to_deepl_target("de") == "DE"
    assert django_to_deepl_target("fr") == "FR"
    assert django_to_deepl_target("nl") == "NL"
    assert django_to_deepl_target("ja") == "JA"


def test_deepl_lang_mapping_english_default():
    """'en' maps to 'EN-US' (DeepL requires a regional variant)."""
    assert django_to_deepl_target("en") == "EN-US"


def test_deepl_lang_mapping_portuguese_default():
    """'pt' maps to 'PT-BR' (DeepL requires a regional variant)."""
    assert django_to_deepl_target("pt") == "PT-BR"


def test_deepl_lang_mapping_regional_variant():
    """Regional variants like 'pt-br' are uppercased as-is."""
    assert django_to_deepl_target("pt-br") == "PT-BR"
    assert django_to_deepl_target("zh-hans") == "ZH-HANS"
    assert django_to_deepl_target("en-gb") == "EN-GB"


# --- DeepL batching tests ---


def test_deepl_batch_under_limit():
    """Texts under both limits stay in a single batch."""
    provider = DeepLProvider(api_key="test-key")
    texts = ["Hello", "World", "Test"]
    batches = provider.batch(texts, "de")
    assert batches == [["Hello", "World", "Test"]]


def test_deepl_batch_over_50_texts():
    """More than 50 texts are split into multiple batches."""
    provider = DeepLProvider(api_key="test-key")
    texts = [f"String {i}" for i in range(120)]
    batches = provider.batch(texts, "de")

    assert len(batches) == 3  # 50 + 50 + 20
    assert len(batches[0]) == 50
    assert len(batches[1]) == 50
    assert len(batches[2]) == 20

    # All texts accounted for
    flat = [t for batch in batches for t in batch]
    assert flat == texts


def test_deepl_batch_large_texts():
    """Texts exceeding 128KB are split by size."""
    provider = DeepLProvider(api_key="test-key")
    # Each text is ~10KB, so 128KB limit fits ~12 texts
    large_text = "A" * 10_000
    texts = [large_text] * 20
    batches = provider.batch(texts, "de")

    assert len(batches) > 1
    # Each batch should be at most 128KB
    for batch in batches:
        total_size = sum(len(t.encode("utf-8")) for t in batch)
        assert total_size <= 128 * 1024


def test_deepl_batch_empty():
    """Empty input returns empty list."""
    provider = DeepLProvider(api_key="test-key")
    batches = provider.batch([], "de")
    assert batches == []


def test_deepl_batch_single_oversized_text():
    """A single text larger than 128KB goes into its own batch."""
    provider = DeepLProvider(api_key="test-key")
    huge_text = "B" * (200 * 1024)  # 200KB
    texts = ["small", huge_text, "also small"]
    batches = provider.batch(texts, "de")

    # "small" in first batch, huge_text overflows to second, "also small" in third
    assert len(batches) == 3
    assert batches[0] == ["small"]
    assert batches[1] == [huge_text]
    assert batches[2] == ["also small"]


# --- DeepL translate tests ---


def test_deepl_translate_basic(mocker):
    """DeepLProvider.translate returns translated texts."""
    provider = DeepLProvider(api_key="test-key")

    mock_result_1 = MagicMock()
    mock_result_1.text = "Hallo"
    mock_result_2 = MagicMock()
    mock_result_2.text = "Welt"

    provider._translator.translate_text = MagicMock(
        return_value=[mock_result_1, mock_result_2]
    )

    result = provider.translate(["Hello", "World"], "de")
    assert result == ["Hallo", "Welt"]

    provider._translator.translate_text.assert_called_once_with(
        ["Hello", "World"],
        source_lang=None,
        target_lang="DE",
        preserve_formatting=True,
        tag_handling="html",
    )


def test_deepl_translate_strips_trailing_dot():
    """Strip trailing dot added by DeepL when source has none."""
    provider = DeepLProvider(api_key="test-key")

    sources = ["Hello", "World", "Done.", ".", "OK"]
    raw_translations = ["Hallo.", "Welt.", "Fertig.", ".", "Gut"]

    mock_results = []
    for text in raw_translations:
        m = MagicMock()
        m.text = text
        mock_results.append(m)

    provider._translator.translate_text = MagicMock(return_value=mock_results)

    result = provider.translate(sources, "de")
    assert result == [
        "Hallo",  # source no dot, translation dot -> stripped
        "Welt",  # source no dot, translation dot -> stripped
        "Fertig.",  # source has dot, translation dot -> kept
        ".",  # source is just a dot -> kept
        "Gut",  # neither has dot -> no change
    ]


def test_deepl_translate_skips_empty_texts():
    """Empty texts are not sent to DeepL (deepl 2.x rejects them)."""
    provider = DeepLProvider(api_key="test-key")
    results = [MagicMock(text="Hallo"), MagicMock(text="Welt")]
    provider._translator.translate_text = MagicMock(return_value=results)

    assert provider.translate(["", "Hello", "", "World"], "de", source_lang="en") == [
        "",
        "Hallo",
        "",
        "Welt",
    ]
    args, kwargs = provider._translator.translate_text.call_args
    assert args[0] == ["Hello", "World"]
    assert kwargs["source_lang"] == "EN"


def test_deepl_translate_all_empty_texts_skips_api():
    provider = DeepLProvider(api_key="test-key")
    provider._translator.translate_text = MagicMock()

    assert provider.translate(["", ""], "de") == ["", ""]
    provider._translator.translate_text.assert_not_called()


def test_deepl_translate_uses_mapped_lang(mocker):
    """DeepLProvider.translate converts language codes for the API."""
    provider = DeepLProvider(api_key="test-key")

    mock_result = MagicMock()
    mock_result.text = "Hello"

    provider._translator.translate_text = MagicMock(return_value=[mock_result])

    provider.translate(["Hi"], "en")

    provider._translator.translate_text.assert_called_once_with(
        ["Hi"],
        source_lang=None,
        target_lang="EN-US",
        preserve_formatting=True,
        tag_handling="html",
    )


# --- DeepL error handling tests ---


def test_deepl_translate_auth_error():
    """DeepL auth error raises CommandError."""
    provider = DeepLProvider(api_key="bad-key")
    provider._translator.translate_text = MagicMock(
        side_effect=deepl.AuthorizationException("Invalid auth key")
    )

    with pytest.raises(CommandError, match="DeepL authentication failed"):
        provider.translate(["Hello"], "de")


def test_deepl_translate_quota_error():
    """DeepL quota error raises CommandError."""
    provider = DeepLProvider(api_key="test-key")
    provider._translator.translate_text = MagicMock(
        side_effect=deepl.QuotaExceededException("Quota exceeded")
    )

    with pytest.raises(CommandError, match="DeepL character quota exceeded"):
        provider.translate(["Hello"], "de")


def test_deepl_translate_rate_limit_error():
    """DeepL rate limit error raises CommandError."""
    provider = DeepLProvider(api_key="test-key")
    provider._translator.translate_text = MagicMock(
        side_effect=deepl.TooManyRequestsException("Too many requests")
    )

    with pytest.raises(CommandError, match="DeepL rate limit exceeded"):
        provider.translate(["Hello"], "de")


def test_deepl_translate_generic_error():
    """Generic DeepL API error raises CommandError."""
    provider = DeepLProvider(api_key="test-key")
    provider._translator.translate_text = MagicMock(
        side_effect=deepl.DeepLException("Something went wrong")
    )

    with pytest.raises(CommandError, match="DeepL API error"):
        provider.translate(["Hello"], "de")


# --- DeepL placeholder protection tests ---


def test_deepl_translate_protects_placeholders():
    """Placeholders are replaced with email tokens before sending and restored after."""
    provider = DeepLProvider(api_key="test-key")

    mock_result = MagicMock()
    mock_result.text = "Verfügbar in ph0@tb.x ab ph1@tb.x"

    provider._translator.translate_text = MagicMock(return_value=[mock_result])

    result = provider.translate(["Available in %(country)s from %(start_date)s"], "de")
    assert result == ["Verfügbar in %(country)s ab %(start_date)s"]

    # Verify email tokens were sent to the API
    sent_texts = provider._translator.translate_text.call_args[0][0]
    assert sent_texts == ["Available in ph0@tb.x from ph1@tb.x"]

    # Verify tag_handling="html" is always used
    call_kwargs = provider._translator.translate_text.call_args[1]
    assert call_kwargs["tag_handling"] == "html"


def test_deepl_translate_preserves_html_with_placeholders():
    """HTML tags in source text are preserved through translation (regression test)."""
    provider = DeepLProvider(api_key="test-key")

    source = 'Click <a href="/shop">%(name)s</a> & visit <b>us</b>'

    mock_result = MagicMock()
    # With tag_handling="html", DeepL preserves HTML tags but encodes & as &amp;
    mock_result.text = (
        'Klicken Sie auf <a href="/shop">ph0@tb.x</a> &amp; besuchen Sie <b>uns</b>'
    )

    provider._translator.translate_text = MagicMock(return_value=[mock_result])

    result = provider.translate([source], "de")
    # html.unescape() decodes &amp; back to &
    assert result == [
        'Klicken Sie auf <a href="/shop">%(name)s</a> & besuchen Sie <b>uns</b>'
    ]

    call_kwargs = provider._translator.translate_text.call_args[1]
    assert call_kwargs["tag_handling"] == "html"


def test_deepl_translate_no_placeholders_unchanged():
    """Texts without placeholders pass through normally."""
    provider = DeepLProvider(api_key="test-key")

    mock_result = MagicMock()
    mock_result.text = "Hallo Welt"

    provider._translator.translate_text = MagicMock(return_value=[mock_result])

    result = provider.translate(["Hello World"], "de")
    assert result == ["Hallo Welt"]

    sent_texts = provider._translator.translate_text.call_args[0][0]
    assert sent_texts == ["Hello World"]


# --- DeepL email placeholder tests ---


@pytest.mark.parametrize(
    "text, expected_replaced, expected_originals",
    [
        ("%(country)s", "ph0@tb.x", ["%(country)s"]),
        (
            "Available in %(country)s from %(start_date)s",
            "Available in ph0@tb.x from ph1@tb.x",
            ["%(country)s", "%(start_date)s"],
        ),
        (
            "{name} has {count} items",
            "ph0@tb.x has ph1@tb.x items",
            ["{name}", "{count}"],
        ),
        ("%s items", "ph0@tb.x items", ["%s"]),
        ("No placeholders", "No placeholders", []),
        ("", "", []),
    ],
)
def test_replace_placeholders_with_emails(text, expected_replaced, expected_originals):
    """_replace_placeholders_with_emails swaps placeholders for email tokens."""
    replaced, originals = _replace_placeholders_with_emails(text)
    assert replaced == expected_replaced
    assert originals == expected_originals


@pytest.mark.parametrize(
    "text, originals, expected",
    [
        ("ph0@tb.x", ["%(country)s"], "%(country)s"),
        (
            "Dostupno u ph0@tb.x od ph1@tb.x",
            ["%(country)s", "%(start_date)s"],
            "Dostupno u %(country)s od %(start_date)s",
        ),
        ("no tokens here", [], "no tokens here"),
        ("", [], ""),
        # Out-of-range index left as-is
        ("ph5@tb.x", ["%(name)s"], "ph5@tb.x"),
    ],
)
def test_restore_email_placeholders(text, originals, expected):
    """_restore_email_placeholders swaps email tokens back to originals."""
    assert _restore_email_placeholders(text, originals) == expected


@pytest.mark.parametrize(
    "lang", ["hr", "sr", "bs", "sq", "mk", "de", "fr", "it", "ja", "nl"]
)
def test_deepl_translate_uses_email_placeholders(lang):
    """All languages use email-shaped placeholders and tag_handling=html."""
    provider = DeepLProvider(api_key="test-key")

    mock_result = MagicMock()
    mock_result.text = "Translated ph0@tb.x and ph1@tb.x"

    provider._translator.translate_text = MagicMock(return_value=[mock_result])

    result = provider.translate(["Available in %(country)s from %(start_date)s"], lang)
    assert result == ["Translated %(country)s and %(start_date)s"]

    # Verify email tokens were sent
    sent_texts = provider._translator.translate_text.call_args[0][0]
    assert sent_texts == ["Available in ph0@tb.x from ph1@tb.x"]

    # Verify tag_handling="html" is always used
    call_kwargs = provider._translator.translate_text.call_args[1]
    assert call_kwargs["tag_handling"] == "html"


def test_deepl_translate_unescapes_html_entities():
    """html.unescape() decodes entities produced by tag_handling=html."""
    provider = DeepLProvider(api_key="test-key")

    mock_result = MagicMock()
    # DeepL with tag_handling="html" encodes < > & as entities
    mock_result.text = "Koristite operatore &lt; ili &gt; (npr. &lt;100 ili &gt;50)"

    provider._translator.translate_text = MagicMock(return_value=[mock_result])

    result = provider.translate(["Use < or > operators (e.g. <100 or >50)"], "hr")
    assert result == ["Koristite operatore < ili > (npr. <100 ili >50)"]


def test_deepl_translate_preserves_source_entities():
    """Source text with HTML entities is NOT unescaped (entities are intentional)."""
    provider = DeepLProvider(api_key="test-key")

    mock_result = MagicMock()
    # Source already has &lt; &gt; entities — DeepL preserves them as-is
    mock_result.text = "Koristite operatore &lt; ili &gt; (npr. &lt;100 ili &gt;50)"

    provider._translator.translate_text = MagicMock(return_value=[mock_result])

    # Source contains HTML entities — they should be preserved in output
    source = "Use &lt; or &gt; operators (e.g. &lt;100 or &gt;50)"
    result = provider.translate([source], "hr")
    assert result == ["Koristite operatore &lt; ili &gt; (npr. &lt;100 ili &gt;50)"]


def test_deepl_translate_mixed_batch_entities():
    """Batch with plain text and HTML content handles each correctly."""
    provider = DeepLProvider(api_key="test-key")

    mock_r1 = MagicMock()
    mock_r1.text = "ja &amp; ti"  # plain source → should unescape
    mock_r2 = MagicMock()
    mock_r2.text = "koristite &lt;b&gt; za podebljano"  # HTML source → keep

    provider._translator.translate_text = MagicMock(return_value=[mock_r1, mock_r2])

    sources = ["me & you", "use &lt;b&gt; for bold"]
    result = provider.translate(sources, "hr")
    assert result == [
        "ja & ti",  # unescaped: source had plain &
        "koristite &lt;b&gt; za podebljano",  # preserved: source had entities
    ]


# --- DeepL import guard test ---


def test_deepl_import_guard_raises_error(monkeypatch):
    """Missing deepl package raises CommandError with install instructions."""
    # Temporarily remove deepl from sys.modules
    original = sys.modules.pop("deepl", None)
    # Also remove our provider module so it re-imports
    sys.modules.pop("translatebot_django.providers.deepl", None)

    original_import = builtins.__import__

    def mock_import(name, *args, **kwargs):
        if name == "deepl":
            raise ImportError("No module named 'deepl'")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", mock_import)

    try:
        from translatebot_django.providers.deepl import _get_deepl_module

        with pytest.raises(CommandError, match="pip install translatebot-django"):
            _get_deepl_module()
    finally:
        # Restore
        if original:
            sys.modules["deepl"] = original
        sys.modules.pop("translatebot_django.providers.deepl", None)


def _deepl_provider_returning(raw_translations):
    """DeepLProvider whose API call returns the given texts."""
    provider = DeepLProvider(api_key="test-key")
    mock_results = []
    for text in raw_translations:
        m = MagicMock()
        m.text = text
        mock_results.append(m)
    provider._translator.translate_text = MagicMock(return_value=mock_results)
    return provider


def test_deepl_translate_restores_all_caps():
    """DeepL's newer models drop all-caps casing; it is restored when the
    source text is written in all caps (issue #251)."""
    sources = [
        "STAN NA PRODAJU",  # all caps -> restored
        "NOVOGRADNJA",  # single long all-caps word -> restored
        "Stan na prodaju",  # regular casing -> untouched
        "Prodaje se STAN u centru",  # partly caps -> untouched
    ]
    provider = _deepl_provider_returning(
        [
            "Apartment for sale",
            "New Construction",
            "Apartment for sale",
            "Apartment for sale in the center",
        ]
    )

    result = provider.translate(sources, "en")

    assert result == [
        "APARTMENT FOR SALE",
        "NEW CONSTRUCTION",
        "Apartment for sale",
        "Apartment for sale in the center",
    ]


def test_deepl_translate_all_caps_leaves_short_acronyms_alone():
    """A single short all-caps word is likely an acronym whose translation
    must keep its own casing."""
    provider = _deepl_provider_returning(["Häufig gestellte Fragen", "Gut", "123"])

    result = provider.translate(["FAQ", "OK", "123"], "de")

    assert result == ["Häufig gestellte Fragen", "Gut", "123"]


def test_deepl_translate_all_caps_keeps_tags_entities_and_placeholders():
    """Restoring all caps must not uppercase HTML tags, entities or format
    placeholders."""
    sources = [
        '<p class="lead">STAN NA PRODAJU</p>',
        "DOBRODOŠLI %(name)s U {city}",
        "KUPI &amp; PRODAJ STAN",
    ]
    provider = _deepl_provider_returning(
        [
            '<p class="lead">Apartment for sale</p>',
            "Welcome ph0@tb.x to ph1@tb.x",
            "Buy &amp; sell apartment",
        ]
    )

    result = provider.translate(sources, "en")

    assert result == [
        '<p class="lead">APARTMENT FOR SALE</p>',
        "WELCOME %(name)s TO {city}",
        "BUY &amp; SELL APARTMENT",
    ]


@pytest.mark.parametrize(
    ("django_code", "deepl_code"),
    [("hr", "HR"), ("en-us", "EN"), ("pt-br", "PT"), ("zh-hans", "ZH")],
)
def test_django_to_deepl_source(django_code, deepl_code):
    """DeepL source languages carry no regional variant."""
    assert django_to_deepl_source(django_code) == deepl_code


def test_deepl_translate_passes_source_lang():
    """A known source language is sent along, so DeepL doesn't have to
    detect it per text (issue #251)."""
    provider = _deepl_provider_returning(["Apartment"])

    provider.translate(["Stan"], "en", source_lang="hr")

    provider._translator.translate_text.assert_called_once_with(
        ["Stan"],
        source_lang="HR",
        target_lang="EN-US",
        preserve_formatting=True,
        tag_handling="html",
    )

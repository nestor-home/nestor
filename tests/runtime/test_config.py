"""The configuration file: validated before anything starts, secrets from the environment and the
`.env` next to it."""

import logging
import re
from pathlib import Path

import pytest

from nestor.core import Unit
from nestor.modules.channels import Address
from nestor.runtime import ConfigError, load_config
from nestor.runtime.config import environment, parse_config

VALID = """
persona:
  name: Richie
  character: Tu es Richie.
household:
  - id: mathis
    name: Mathis
    accounts: ["telegram:42", "voice:salon"]
    reach: telegram:42
models:
  haiku:
    type: language
    provider: openai-compatible
    api_key: ${OPENROUTER_API_KEY}
    model: anthropic/claude-haiku-5.5
channels:
  - kind: telegram
    token: ${TELEGRAM_TOKEN}
"""
ENV = {"OPENROUTER_API_KEY": "sk-test", "TELEGRAM_TOKEN": "123:abc"}


def test_a_valid_file_gives_people_adapters_and_secrets() -> None:
    config = parse_config(VALID, ENV)

    person = config.household[0].to_person()
    assert (person.name, person.reach) == ("Mathis", Address("telegram", "42"))
    assert [str(a) for a in person.accounts] == ["telegram:42", "voice:salon"]
    assert (config.models["haiku"].type, config.models["haiku"].provider) == ("language", "openai-compatible")
    assert config.models["haiku"].settings() == {"api_key": "sk-test", "model": "anthropic/claude-haiku-5.5"}
    assert config.channels[0].settings() == {"token": "123:abc"}


TWO_MODELS = VALID.replace(
    "channels:",
    "  local: {type: language, provider: openai-compatible, base_url: http://localhost:11434/v1, model: qwen3}"
    "\nchannels:",
)


def test_a_single_model_takes_every_role() -> None:
    roles = parse_config(VALID, ENV).roles(["haiku"])
    assert set(roles.values()) == {"haiku"} and set(roles) == {
        "spoken",
        "written",
        "alerts",
        "consolidation",
    }


def test_roles_take_the_models_named_and_fall_back_on_each_other() -> None:
    def roles(extra: str) -> dict[str, str]:
        return parse_config(TWO_MODELS + extra, ENV).roles(["haiku", "local"])

    assert roles("agent: {spoken: haiku, written: local}\n") == {
        "spoken": "haiku",
        "written": "local",
        "alerts": "local",
        "consolidation": "local",
    }, "the alerts and the consolidation take the written model by default"
    assert roles("agent: {spoken: haiku}\nmemory: {consolidation: local}\n") == {
        "spoken": "haiku",
        "written": "haiku",
        "alerts": "haiku",
        "consolidation": "local",
    }, "the written one takes the spoken one, and a role named takes its model"


@pytest.mark.parametrize(
    ("extra", "error"),
    [
        ("agent: {written: sonnet}\n", "agent: Value error, written: no model named 'sonnet' in models (haiku, local)"),
        ("agent: {written: local}\nalerts: {model: mini}\n", "alerts: Value error, model: no model named 'mini'"),
    ],
)
def test_a_role_must_name_a_declared_model(extra: str, error: str) -> None:
    with pytest.raises(ConfigError, match=re.escape(error)):
        parse_config(TWO_MODELS + extra, ENV)


def with_fallbacks(**fallbacks: str) -> str:
    """Three language models and an embedding one, each falling back as said."""
    models = {
        "haiku": "type: language, provider: openai-compatible, base_url: https://openrouter.ai/api/v1, api_key: k",
        "local": "type: language, provider: openai-compatible, base_url: http://localhost:11434/v1",
        "spare": "type: language, provider: openai-compatible, base_url: http://pi:8080/v1",
        "vectors": "type: embedding, provider: openai-compatible, base_url: http://pi:8081/v1",
    }
    lines = [
        f"  {key}: {{{settings}, model: m{', fallback: ' + fallbacks[key] if key in fallbacks else ''}}}"
        for key, settings in models.items()
    ]
    return VALID.replace(
        VALID[VALID.index("models:") : VALID.index("channels:")], "models:\n" + "\n".join(lines) + "\n"
    )


def test_a_model_s_price_is_read_by_the_configuration_as_providers_write_prices() -> None:
    priced = VALID.replace(
        "    model: anthropic/claude-haiku-5.5\n",
        "    model: anthropic/claude-haiku-5.5\n    price: {input_tokens: 1, output_tokens: 5, audio_minutes: 0.006}\n",
    )
    haiku = parse_config(priced, ENV).models["haiku"]
    assert "price" not in haiku.settings(), "the configuration reads it, not the model's plugin"
    assert haiku.price is not None
    assert haiku.price.by_unit() == {Unit.INPUT_TOKENS: 1, Unit.OUTPUT_TOKENS: 5, Unit.AUDIO_SECONDS: 0.006}
    for wrong in ("{input_tokens: -1}", "{tokens: 1}"):
        with pytest.raises(ConfigError, match=r"models\.haiku\.price"):
            parse_config(priced.replace("{input_tokens: 1, output_tokens: 5, audio_minutes: 0.006}", wrong), ENV)


def test_a_model_falls_back_on_others_in_turn() -> None:
    config = parse_config(with_fallbacks(local="haiku", haiku="spare"), ENV)
    assert config.chain("local") == ("local", "haiku", "spare")
    assert config.chain("spare") == ("spare",)
    assert "fallback" not in config.models["local"].settings(), "the configuration reads it, not the model's plugin"


def test_a_single_model_with_a_fallback_still_takes_every_role() -> None:
    config = parse_config(with_fallbacks(local="haiku", haiku="spare"), ENV)
    assert set(config.roles(["haiku", "local", "spare"]).values()) == {"local"}


@pytest.mark.parametrize(
    ("fallbacks", "error"),
    [
        ({"local": "sonnet"}, "local.fallback: no model named 'sonnet' in models (haiku, local, spare, vectors)"),
        ({"local": "local"}, "local.fallback: local → local falls back in a circle"),
        ({"local": "haiku", "haiku": "local"}, "haiku.fallback: haiku → local → haiku falls back in a circle"),
        ({"local": "vectors"}, "local.fallback: only a language model falls back, on another language model"),
        ({"vectors": "local"}, "vectors.fallback: only a language model falls back, on another language model"),
    ],
)
def test_a_fallback_is_another_language_model_without_a_circle(fallbacks: dict[str, str], error: str) -> None:
    with pytest.raises(ConfigError, match=re.escape(error)):
        parse_config(with_fallbacks(**fallbacks), ENV)


def test_with_several_models_that_answer_the_agent_says_which() -> None:
    config = parse_config(TWO_MODELS, ENV)
    with pytest.raises(ConfigError, match=re.escape("agent: several models can answer (haiku, local)")):
        config.roles(["haiku", "local"])
    assert config.roles(["haiku"])["written"] == "haiku", "a model that embeds is never a default"


def test_a_model_name_is_one_word() -> None:
    with pytest.raises(ConfigError, match="'claude haiku' cannot name a model"):
        parse_config(VALID.replace("  haiku:", "  claude haiku:"), ENV)


@pytest.mark.parametrize(
    ("thresholds", "accepted"),
    [
        ("history_events: 120\n  compact_after_events: 80\n  compact_keeps_events: 30", True),
        ("compact_after_events: 60", False),  # as many as a turn reads: what falls between is never summed up
        ("compact_keeps_events: 40", False),  # kept as many as it waits for: nothing left to sum up
    ],
)
def test_a_conversation_is_summed_up_before_a_turn_stops_reading_it(thresholds: str, accepted: bool) -> None:
    text = f"{VALID}agent:\n  {thresholds}\n"
    if accepted:
        assert parse_config(text, ENV).agent.compact_after_events == 80
    else:
        with pytest.raises(ConfigError, match="compact_keeps_events < compact_after_events < history_events"):
            parse_config(text, ENV)


def test_a_household_that_says_nothing_is_english_speaking_on_utc() -> None:
    persona = parse_config(VALID + "admin: {}\n", ENV).persona
    assert (persona.languages, persona.timezone) == (("en",), "UTC")


def test_live_peers_reach_nestor_directly_unless_a_relay_is_configured() -> None:
    assert parse_config(VALID, ENV).ice.servers().servers("salon") == ()
    relayed = "ice: {stun: 'stun:r.example.org:3478', turn: ['turn:r.example.org:3478?transport=udp'], secret: s}\n"
    stun, turn = parse_config(VALID + relayed, ENV).ice.servers().servers("salon")
    assert stun.urls == ("stun:r.example.org:3478",) and stun.username is None
    assert turn.urls == ("turn:r.example.org:3478?transport=udp",) and turn.username and turn.credential


def test_a_missing_secret_is_named() -> None:
    with pytest.raises(ConfigError, match="TELEGRAM_TOKEN is not set"):
        parse_config(VALID, {"OPENROUTER_API_KEY": "sk"})


def test_without_a_dot_env_the_environment_is_used_as_is(tmp_path: Path) -> None:
    config = tmp_path / "nestor.yaml"
    config.write_text(VALID)
    assert environment(config, ENV) == ENV
    with pytest.raises(ConfigError, match=r"TELEGRAM_TOKEN is not set \(in the environment or the \.env next"):
        load_config(config, environment(config, {"OPENROUTER_API_KEY": "sk"}))
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path / "absent.yaml")


DOT_ENV = """# written by nestor init, then filled by hand
export OPENROUTER_API_KEY=sk-from-file
TELEGRAM_TOKEN="123:abc # inside quotes"
LITERAL='p$ss ${HOME}'
EMPTY=
INLINE=value # a comment after a value
"""


def test_the_dot_env_next_to_the_file_fills_what_the_environment_lacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "home" / "nestor.yaml"
    config.parent.mkdir()
    config.write_text(VALID)
    (config.parent / ".env").write_text(DOT_ENV)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("TELEGRAM_TOKEN", "999:from-the-shell")
    monkeypatch.chdir(tmp_path)  # the file next to the configuration, not the one of the working directory

    found = environment(config)
    assert {k: found[k] for k in ("OPENROUTER_API_KEY", "LITERAL", "EMPTY", "INLINE")} == {
        "OPENROUTER_API_KEY": "sk-from-file",
        "LITERAL": "p$ss ${HOME}",
        "EMPTY": "",
        "INLINE": "value",
    }
    loaded = load_config(config)  # by default, the process environment completed by the file
    assert loaded.models["haiku"].settings()["api_key"] == "sk-from-file"
    assert loaded.channels[0].settings() == {"token": "999:from-the-shell"}  # the environment wins

    monkeypatch.delenv("TELEGRAM_TOKEN")
    assert load_config(config).channels[0].settings() == {"token": "123:abc # inside quotes"}


def test_a_line_the_dot_env_cannot_parse_is_skipped_with_its_line_named(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config = tmp_path / "nestor.yaml"
    (tmp_path / ".env").write_text('OPENROUTER_API_KEY=sk\nnot a variable\n"unclosed\nTELEGRAM_TOKEN=1:a\n')
    with caplog.at_level(logging.WARNING):
        found = environment(config, {})
    assert found == {"OPENROUTER_API_KEY": "sk", "TELEGRAM_TOKEN": "1:a"}
    assert "line 2" in caplog.text


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("persona: [unclosed", "not valid YAML"),
        (VALID.replace("household:", "people:"), "household: Field required"),
        (VALID.replace("  name: Richie", "  name: Richie\n  mood: grumpy"), "persona.mood: Extra inputs"),
        (VALID.replace('"voice:salon"', '"voice"'), "invalid account 'voice'"),
        (VALID.replace('"voice:salon"', '"voice:*"'), "not anyone"),
        (VALID.replace("channels:\n  - kind: telegram\n    token: ${TELEGRAM_TOKEN}", "channels: []"), "channels"),
        (VALID + "initiative: {quiet_hours: late}\n", "initiative.quiet_hours: .*HH:MM-HH:MM"),
        (VALID + "memory: {upkeep_at: 23:15}\n", 'memory.upkeep_at: .*quoted: "03:30"'),
        (VALID.replace("  name: Richie", f"  name: {'R' * 65}"), "persona.name: String should have at most 64"),
        (VALID.replace("  name: Richie", "  name: ' '"), "persona.name: String should match"),
        (VALID.replace("  name: Richie", "  name: '!!!'"), "persona.name: String should match"),
        (VALID.replace("  name: Richie", "  name: Richie\n  languages: []"), "persona.languages: .*at least 1"),
        (VALID.replace("  name: Richie", "  name: Richie\n  languages: [fr-FR, fr-CA]"), "fr more than once"),
        (VALID.replace("  name: Richie", "  name: Richie\n  languages: [fr_FR]"), "persona.languages.0: String"),
        (VALID + "ice: {turn: ['turn:relay.example.org']}\n", "ice: .*shared secret, or a username"),
        (VALID + "ice: {turn: ['turn:r.example.org'], secret: s, username: u, credential: c}\n", "ice: .*one of"),
        (VALID + "ice: {secret: s}\n", "ice: .*need a TURN server"),
        (VALID + "ice: {turn: ['turn:r.example.org'], username: u}\n", "ice: .*go together"),
        (VALID + "ice: {stun: 'turn:r.example.org'}\n", "ice.stun: String should match"),
        (VALID + "ice: {turn: ['turn:r.example.org?transport=tls'], secret: s}\n", "ice.turn.0: String should match"),
        (VALID + "ice: {stun: 'stuns:r.example.org:5349'}\n", "ice.stun: String should match"),
        (VALID + "ice: {turn: ['turns:r.example.org:5349?transport=udp'], secret: s}\n", "ice.turn.0: String should"),
    ],
    ids=[
        "yaml",
        "missing-section",
        "unknown-key",
        "bad-account",
        "anyone-account",
        "no-channel",
        "quiet-hours",
        "unquoted-time",
        "name-too-long",
        "blank-name",
        "name-without-a-letter",
        "no-language",
        "a-language-twice",
        "not-a-language-tag",
        "relay-without-credentials",
        "relay-with-both-credentials",
        "secret-without-relay",
        "username-without-password",
        "stun-named-turn",
        "transport-webrtc-cannot-use",
        "stun-over-tls-the-core-drops",
        "tls-relay-over-udp",
    ],
)
def test_an_invalid_file_says_where_and_why(text: str, reason: str) -> None:
    with pytest.raises(ConfigError, match=reason):
        parse_config(text, ENV)

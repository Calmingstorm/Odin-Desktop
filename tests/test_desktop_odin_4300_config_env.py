"""Odin 4.27.6 (#757): an unset ${VAR} in a configuration comment no longer stops startup.

Odin's cases from tests/test_config_schema_validators.py (4.30.0), in Desktop form: his
whole-document substitution cases run unchanged; his load_config cases drop the `discord:`
section (Desktop's configuration has none). His Discord token, tracked-template and package
.env cases build surfaces Desktop does not have.
"""
from __future__ import annotations

import pytest

from src.config.schema import _substitute_config_env_vars, load_config


class TestSubstituteConfigEnvVars:
    """Whole-document substitution: a comment never needs its placeholder set."""

    @pytest.mark.parametrize("text", [
        "# token: ${ODIN_MISSING_VAR}\nport: 3000\n",
        "port: 3000  # was ${ODIN_MISSING_VAR}\n",
        "web: {port: 3000,  # was ${ODIN_MISSING_VAR}\n  host: 127.0.0.1}\n",
        # Nothing is constructed, so aliases can neither recurse nor multiply.
        "# ${ODIN_MISSING_VAR}\nunused: &loop [*loop]\n",
        "".join(
            f"l{n}: &l{n} [{', '.join([f'*l{n - 1}' if n else 'x'] * 10)}]\n" for n in range(9)
        ) + "# ${ODIN_MISSING_VAR}\n",
        # PyYAML folds a block scalar's header comment into its token (round 2).
        "identity: |- # optional ${ODIN_MISSING_VAR}\n  review identity\n",
        "identity: > # optional ${ODIN_MISSING_VAR}\n  review identity\n",
        "%ODIN arg # ${ODIN_MISSING_VAR}\n---\na: 1\n",
    ])
    def test_unset_placeholder_in_a_comment_is_left_as_written(self, monkeypatch, text):
        monkeypatch.delenv("ODIN_MISSING_VAR", raising=False)
        assert _substitute_config_env_vars(text) == text

    @pytest.mark.parametrize("text", [
        "token: ${ODIN_MISSING_VAR}\n",
        'token: "${ODIN_MISSING_VAR}"\n',
        'env: { "API_KEY": "${ODIN_MISSING_VAR}" }\n',
        "${ODIN_MISSING_VAR}: key\n",
        "hosts:\n  - ${ODIN_MISSING_VAR}\n",
        # Construction would decode or discard these (Odin's PR #757 review).
        'audit:\n  hmac_key: !!binary "${ODIN_MISSING_VAR}"\n',
        'web:\n  <<: {api_token: "${ODIN_MISSING_VAR}"}\n  api_token: ""\n',
        "anchor: &${ODIN_MISSING_VAR} 1\n",
        # A '#' line inside a block scalar is content, not a comment.
        "prompt: |\n  # Heading ${ODIN_MISSING_VAR}\n",
        "identity: |- # header comment\n  # live ${ODIN_MISSING_VAR}\n",
        # YAML ignores an unknown directive's arguments, but they are not a comment.
        "%ODIN ${ODIN_MISSING_VAR}\n---\na: 1\n",
    ])
    def test_unset_placeholder_in_live_yaml_still_raises(self, monkeypatch, text):
        monkeypatch.delenv("ODIN_MISSING_VAR", raising=False)
        with pytest.raises(ValueError, match="ODIN_MISSING_VAR is not set"):
            _substitute_config_env_vars(text)

    def test_live_values_substitute_beside_commented_unset_ones(self, monkeypatch):
        monkeypatch.setenv("ODIN_TEST_VAR", "resolved")
        monkeypatch.delenv("ODIN_MISSING_VAR", raising=False)
        monkeypatch.delenv("ODIN_MISSING_PORT", raising=False)
        text = (
            "token: ${ODIN_TEST_VAR}\n# key: ${ODIN_MISSING_VAR}\n"
            "port: ${ODIN_MISSING_PORT:-3000}\n"
        )
        assert _substitute_config_env_vars(text) == (
            "token: resolved\n# key: ${ODIN_MISSING_VAR}\nport: 3000\n"
        )

    def test_the_first_live_unset_placeholder_is_reported(self, monkeypatch):
        for name in ("ODIN_MISSING_A", "ODIN_MISSING_B", "ODIN_MISSING_C"):
            monkeypatch.delenv(name, raising=False)
        text = "# ${ODIN_MISSING_A}\nb: ${ODIN_MISSING_B}\nc: ${ODIN_MISSING_C}\n"
        with pytest.raises(ValueError, match="ODIN_MISSING_B is not set"):
            _substitute_config_env_vars(text)

    def test_text_the_scanner_rejects_keeps_the_strict_error(self, monkeypatch):
        monkeypatch.delenv("ODIN_MISSING_VAR", raising=False)
        with pytest.raises(ValueError, match="ODIN_MISSING_VAR is not set"):
            _substitute_config_env_vars('# ${ODIN_MISSING_VAR}\nweb: "unterminated\n')

    def test_a_comment_placeholder_leaves_the_real_yaml_error_to_report(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.delenv("ODIN_MISSING_VAR", raising=False)
        path = tmp_path / "config.yml"
        path.write_text("# ${ODIN_MISSING_VAR}\ntools: [unterminated\n")
        with pytest.raises(SystemExit, match="Failed to parse"):
            load_config(path)


class TestLoadConfig:
    def _write(self, tmp_path, text):
        p = tmp_path / "config.yml"
        p.write_text(text)
        return p

    @pytest.mark.parametrize("section,leaf", [("audit", "hmac_key"), ("web", "api_token")])
    def test_unset_placeholder_in_a_binary_secret_is_systemexit(
        self, tmp_path, monkeypatch, section, leaf
    ):
        """`!!binary "${QUJD}"` must not decode to the credential "ABC" (PR #757 review)."""
        monkeypatch.delenv("QUJD", raising=False)
        p = self._write(tmp_path, f'{section}:\n  {leaf}: !!binary "${{QUJD}}"\n')
        with pytest.raises(SystemExit, match="Environment variable QUJD is not set"):
            load_config(p)

    def test_a_placeholder_in_a_block_scalar_header_comment_loads(self, tmp_path, monkeypatch):
        monkeypatch.delenv("ODIN_MISSING_VAR", raising=False)
        p = self._write(
            tmp_path,
            "personality:\n"
            "  custom_identity: |- # optional ${ODIN_MISSING_VAR}\n    review identity\n",
        )
        assert load_config(p).personality.custom_identity == "review identity"

    def test_a_commented_unset_placeholder_beside_a_real_config_loads(self, tmp_path,
                                                                      monkeypatch):
        """Desktop: a profile configuration with a commented example still starts."""
        monkeypatch.delenv("ODIN_MISSING_VAR", raising=False)
        p = self._write(tmp_path, "# mcp example: ${ODIN_MISSING_VAR}\ntimezone: UTC\n")
        assert load_config(p).timezone == "UTC"

    def test_validation_failure_is_systemexit(self, tmp_path):
        # Numeric startup compatibility is intentional; malformed types still fail.
        p = self._write(tmp_path, "tools:\n  command_timeout_seconds: invalid\n")
        with pytest.raises(SystemExit, match="validation failed"):
            load_config(p)

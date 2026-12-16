"""Tests for sensitive information protection: secret env storage, recursive audit redaction, and message masking."""

from __future__ import annotations

from pathlib import Path

import pytest

from nekopilot.config import init_workspace_config, load_config
from nekopilot.security.audit import AuditLogger, redact_secrets_in_text, sanitize_args
from nekopilot.security.oauth import OAuthManager


def test_recursive_audit_sanitization_and_inline_secret_redaction(tmp_path: Path) -> None:
    raw_args = {
        "command": (
            "curl -H 'Authorization: Bearer nekooauth_SuperSecretToken123456' "
            "--password my_secret_pwd api.local/v1?api_key=sk-1234567890abcdef1234567890"
        ),
        "nested": {
            "client_secret": "nekosec_raw_nested_secret_99999",
            "items": [
                "normal_value",
                "token=nekomcp_inline_token_abcdef123456",
            ],
        },
    }
    cleaned = sanitize_args(raw_args, max_str_len=500)
    cmd = cleaned["command"]
    assert "nekooauth_SuperSecretToken123456" not in cmd
    assert "my_secret_pwd" not in cmd
    assert "sk-1234567890abcdef1234567890" not in cmd
    assert "***REDACTED***" in cmd

    assert cleaned["nested"]["client_secret"] == "***REDACTED***"
    assert cleaned["nested"]["items"][0] == "normal_value"
    assert "nekomcp_inline_token_abcdef123456" not in cleaned["nested"]["items"][1]

    # AuditLogger.record_sync must also redact secrets embedded in message
    audit = AuditLogger(tmp_path / "audit.jsonl")
    ev = audit.record_sync(
        client_id="test",
        module="terminal",
        tool="term_run_shell",
        args=raw_args,
        decision="ALLOW",
        status="ERROR",
        duration_ms=1.2,
        message="Failed with Bearer nekooauth_LeakedInMessage99999",
    )
    assert "nekooauth_LeakedInMessage99999" not in ev["message"]
    assert "***REDACTED***" in ev["message"]

    # Ensure harmless auth reason text is preserved
    assert "token_expired" in redact_secrets_in_text("Unauthorized (token_expired): missing or invalid")

    # Signed device proofs (v2 format, header, cookie, and dict keys) must be redacted
    fake_sig = "a" * 64
    fake_proof = f"v2.dev_mch_1234567890abcdef.dev_a1b2c3d4e5f6.1800000000.{fake_sig}"
    sanitized_proof_args = sanitize_args(
        {
            "device_proof": fake_proof,
            "raw_header": f"X-Device-Proof: {fake_proof}",
            "raw_cookie": f"Cookie: nekopilot_device_proof={fake_proof}; other=1",
            "inline": f"replayed {fake_proof} from client",
        },
        max_str_len=500,
    )
    assert sanitized_proof_args["device_proof"] == "***REDACTED***"
    assert fake_sig not in sanitized_proof_args["raw_header"]
    assert fake_sig not in sanitized_proof_args["raw_cookie"]
    assert fake_sig not in sanitized_proof_args["inline"]


def test_init_workspace_config_keeps_secrets_in_dotenv_not_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for env_key in (
        "NEKOPILOT_TOKEN",
        "NEKOPILOT_OAUTH_PASSCODE",
        "NEKOPILOT_OAUTH_CLIENT_SECRET",
    ):
        monkeypatch.delenv(env_key, raising=False)

    cfg_path, _, token = init_workspace_config(tmp_path)
    yaml_text = cfg_path.read_text(encoding="utf-8")
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")

    # Plaintext secrets must live in .env, not in config.yaml
    assert token not in yaml_text
    assert "nekosec_" not in yaml_text
    assert f"NEKOPILOT_TOKEN={token}" in env_text
    assert "NEKOPILOT_OAUTH_PASSCODE=" in env_text
    assert "NEKOPILOT_OAUTH_CLIENT_SECRET=nekosec_" in env_text

    # load_config loads .env and resolves all secrets seamlessly
    loaded = load_config(cfg_path)
    assert loaded.auth.tokens[0].resolve_secret() == token
    assert len(loaded.auth.oauth.resolve_approval_passcode()) == 6
    assert loaded.auth.oauth.resolve_static_client_secret().startswith("nekosec_")

    oauth_mgr = OAuthManager(loaded)
    assert oauth_mgr.approval_passcode == loaded.auth.oauth.resolve_approval_passcode()
    static_cli = oauth_mgr.get_client("nekopilot-client")
    assert static_cli is not None
    assert static_cli.client_secret == loaded.auth.oauth.resolve_static_client_secret()

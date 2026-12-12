"""Secret fixtures for the AI sanitizer tests. Every secret is built at runtime (gitleaks)."""

GH_TOKEN = "gh" + "p_" + "Q7" * 18
ANTHROPIC = "sk" + "-ant-" + "api03-" + "Kk4" * 12
AWS = "AK" + "IA" + "QRSTUVWXYZ234567"
JWT = "ey" + "Jhbc.ey" + "Jzdwi.c2lnbmF0dXJl"
PASSWORD = "Tr0ub4dor" + "-and-3-horses"
URL_TOKEN = "tok" + "9f8e7d6c5b4a"
EMAIL_ADDR = "ops.lead" + "@corp-example.com"
PEM_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7"
PEM = "\n".join(
    [
        "-----BEGIN " + "PRIVATE KEY-----",
        PEM_BODY,
        PEM_BODY[::-1],
        "-----END " + "PRIVATE KEY-----",
    ]
)

# (name, the secret that must never leave, the log text containing it)
SECRET_FIXTURES: list[tuple[str, str, str]] = [
    ("github_token", GH_TOKEN, f"git clone https://x/{GH_TOKEN}/repo failed"),
    ("anthropic_key", ANTHROPIC, f"using key {ANTHROPIC} for the call"),
    ("aws_key", AWS, f"aws id {AWS} rejected"),
    ("jwt", JWT, f"id token {JWT} expired"),
    ("email", EMAIL_ADDR, f"notify {EMAIL_ADDR} about the outage"),
    ("password_lower", PASSWORD, f"password={PASSWORD}"),
    ("password_upper", PASSWORD, f"PASSWORD: {PASSWORD}"),
    ("password_quoted", PASSWORD, f'db_password = "{PASSWORD}"'),
    ("env_assignment", PASSWORD, f'API_KEY="{PASSWORD}"'),
    ("suffixed_env", PASSWORD, f"AWS_SECRET_ACCESS_KEY={PASSWORD}"),
    ("url_userinfo", PASSWORD, f"fetch https://deploy:{PASSWORD}@registry.example.org/v2/"),
    ("url_token_userinfo", URL_TOKEN, f"clone https://{URL_TOKEN}@github.example.org/o/r.git"),
    ("bearer", PASSWORD, f"curl -H 'Authorization: Bearer {PASSWORD}'"),
    ("json_log_line", PASSWORD, f'{{"level":"info","client_secret":"{PASSWORD}","step":"push"}}'),
    ("pem_block", PEM_BODY, PEM),
]

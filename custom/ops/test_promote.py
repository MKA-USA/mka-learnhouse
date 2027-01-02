import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import promote as p

DEV = """services:
  app:
    build:
      context: 'https://x/y.git#dev'
    environment:
      - 'A=${A:-}'
      - 'B=${B:-}'
      - 'NEW1=${NEW1:-}'
      - 'C=${C:-}'
      - 'NEW2=${NEW2:-}'
    volumes:
      - data:/d
  db:
    environment:
      - 'P=1'
"""
PROD = """services:
  app:
    build:
      context: 'https://x/y.git#prod'
    environment:
      - 'A=${A:-}'
      - 'B=${B:-}'
      - 'C=${C:-}'
    volumes:
      - data:/d
  db:
    environment:
      - 'P=1'
"""


class EnvPlan(unittest.TestCase):
    def test_plan(self):
        dev = [{"key": "A", "value": "1"}, {"key": "B", "value": "https://ilm-dev.mkausa.org/x"},
               {"key": "C", "value": "same"}, {"key": "MKA_AUTOMATION_CRON_SECRET", "value": "d"},
               {"key": "MKA_AUTOMATION_WEBHOOK_SECRET", "value": "d"}, {"key": "SERVICE_PASSWORD_X", "value": "d"},
               {"key": "N", "value": "n"}]
        prod = [{"key": "A", "value": "0"}, {"key": "B", "value": "https://ilm.mkausa.org/x"},
                {"key": "C", "value": "same"}, {"key": "MKA_AUTOMATION_CRON_SECRET", "value": "p"},
                {"key": "ONLYPROD", "value": "z"}]
        r = p.plan_env(dev, prod)
        ops = {a["key"]: a for a in r["actions"]}
        self.assertEqual(ops["A"]["op"], "update")
        self.assertEqual(ops["N"]["op"], "create")
        self.assertNotIn("B", ops)  # host-rewritten value already equal
        self.assertNotIn("C", ops)
        self.assertEqual(r["gen"], ["MKA_AUTOMATION_WEBHOOK_SECRET"])
        self.assertEqual(r["prod_only"], ["ONLYPROD"])
        self.assertIn("SERVICE_PASSWORD_X", r["skipped"])

    def test_host_rewrite_in_plan(self):
        r = p.plan_env([{"key": "U", "value": "https://ilm-dev.mkausa.org"}], [])
        self.assertEqual(r["actions"][0]["value"], "https://ilm.mkausa.org")

    def test_rewrite_host(self):
        self.assertEqual(p.rewrite_host("a ilm-dev.mkausa.org b"), "a ilm.mkausa.org b")
        self.assertEqual(p.rewrite_host(5), 5)


class Gates(unittest.TestCase):
    def test_passthrough_only(self):
        dev = DEV.replace("- 'NEW1=${NEW1:-}'", "- 'NEW1=literal'").replace("- 'NEW2=${NEW2:-}'", "- NEW2=${OTHER}")
        new, added, manual = p.compose_insert(dev, PROD)
        self.assertEqual(added, [])
        self.assertEqual(manual, [("app", "NEW1"), ("app", "NEW2")])
        self.assertEqual(new, PROD)
        self.assertTrue(p.is_passthrough("      - NEW=${NEW}"))
        self.assertTrue(p.is_passthrough('      - "NEW=${NEW:-x}"'))
        self.assertFalse(p.is_passthrough("      - NEW=${NEW}suffix"))

    def test_flags_and_diff_display(self):
        r = p.plan_env([{"key": "MKA_X_ENABLED", "value": "true"}, {"key": "LEARNHOUSE_DEVELOPMENT_MODE", "value": "true"},
                        {"key": "LEARNHOUSE_AI_API_KEY", "value": "sk-abc"}],
                       [{"key": "MKA_X_ENABLED", "value": "false"}, {"key": "LEARNHOUSE_AI_API_KEY", "value": "old"}])
        keys = {a["key"]: a for a in r["actions"]}
        self.assertNotIn("LEARNHOUSE_DEVELOPMENT_MODE", keys)
        self.assertTrue(p.is_flag("MKA_X_ENABLED") and p.is_flag("LEARNHOUSE_JEV_MODEL") and p.is_flag("A_ORG_IDS"))
        self.assertIn("false \u2192 true", p.show_change(keys["MKA_X_ENABLED"]))
        self.assertNotIn("sk-abc", p.show_change(keys["LEARNHOUSE_AI_API_KEY"]))

    def test_wider_secret_re(self):
        for k in ("DB_PASS", "X_CREDENTIAL", "MY_AUTH_X", "PW_SALT", "AWS_KEY_ID", "TLS_CERT", "SIGNING_X"):
            self.assertTrue(p.is_secret(k, ""), k)

    def test_sync_gate_and_url(self):
        self.assertEqual(p.sync_gate({"memberships_removed": 0, "roles_reverted": 0, "errors": 0}), (True, []))
        self.assertFalse(p.sync_gate({"memberships_removed": 2})[0])
        self.assertTrue(p.coolify_url_ok("https://x") and p.coolify_url_ok("http://127.0.0.1:18000/api/v1"))
        self.assertFalse(p.coolify_url_ok("http://82.29.153.52:8000/api/v1"))


class Defaults(unittest.TestCase):
    def test_defaults(self):
        if "MKA_COOLIFY_URL" not in os.environ:
            self.assertEqual(p.COOLIFY, "https://coolify.mkausa.org/api/v1")
        if "MKA_COOLIFY_KEYCHAIN_SERVICE" not in os.environ:
            self.assertEqual(p.COOLIFY_KEYCHAIN, "MKA_COOLIFY_LAPTOP3")

    def test_missing_compose_raw(self):
        c = p.Coolify.__new__(p.Coolify)
        c.call = lambda *a, **k: {"name": "x"}
        with self.assertRaisesRegex(RuntimeError, "sensitive read"):
            c.compose_raw("u")


class ReviewNits(unittest.TestCase):
    def test_guard_in_coolify_ctor(self):
        old, p.COOLIFY = p.COOLIFY, "http://82.29.153.52:8000/api/v1"
        try:
            with self.assertRaises(RuntimeError):
                p.Coolify()  # raises before touching the keychain
            p.ALLOW_INSECURE = True
            p.guard_coolify_url()
        finally:
            p.COOLIFY, p.ALLOW_INSECURE = old, False

    def test_gated_keys(self):
        for k in ("MKA_GOOGLE_ONLY_DOMAINS", "APP_IMAGE_TAG", "NEXT_PUBLIC_LEARNHOUSE_MULTI_ORG",
                  "MKA_AUTOMATION_TEST_RECIPIENT", "LEARNHOUSE_AI_MODEL_FAST", "MKA_X_ENABLED"):
            self.assertTrue(p.is_flag(k), k)
        self.assertFalse(p.is_flag("PLAIN"))

    def test_passthrough_defaults(self):
        self.assertFalse(p.is_passthrough("      - 'X_SECRET=${X_SECRET:-abc}'"))
        self.assertTrue(p.is_passthrough("      - 'X_SECRET=${X_SECRET:-}'"))
        self.assertFalse(p.is_passthrough("      - 'U=${U:-https://ilm-dev.mkausa.org}'"))
        self.assertTrue(p.is_passthrough("      - 'U=${U:-https://ok}'"))

    def test_non_secret_allowlist(self):
        self.assertFalse(p.is_secret("NEXTAUTH_URL", "https://ilm-dev.mkausa.org"))
        r = p.plan_env([{"key": "MKA_AUTOMATION_CAMPAIGNS_ENABLED", "value": "false"},
                        {"key": "MKA_AUTOMATION_TEST_RECIPIENT", "value": "t@example.org"}],
                       [{"key": "MKA_AUTOMATION_CAMPAIGNS_ENABLED", "value": "true"}])
        # a live campaign on prod stays on and keeps mailing real people; no recipient on prod is a choice, not a gap
        self.assertEqual((r["actions"], r["manual"]), ([], []))
        self.assertEqual(r["kept"], {"MKA_AUTOMATION_CAMPAIGNS_ENABLED": "true", "MKA_AUTOMATION_TEST_RECIPIENT": ""})
        r = p.plan_env([{"key": "NEXTAUTH_URL", "value": "https://ilm-dev.mkausa.org"}], [{"key": "NEXTAUTH_URL", "value": "x"}])
        self.assertEqual(r["actions"][0]["value"], "https://ilm.mkausa.org")
        self.assertIn("\u2192 https://ilm.mkausa.org", p.show_change(r["actions"][0]))


class Secrets(unittest.TestCase):
    def test_secrets_not_copied(self):
        dev = [{"key": k, "value": "v"} for k in (
            "NEXTAUTH_SECRET", "POSTGRES_PASSWORD", "LEARNHOUSE_AUTH_JWT_SECRET_KEY", "SOME_API_TOKEN",
            "MY_DSN", "LEARNHOUSE_GOOGLE_CLIENT_SECRET", "NEXT_PUBLIC_TURNSTILE_SITE_KEY", "PLAIN")]
        dev.append({"key": "REDIS_X", "value": "redis://u:pw@h:6379/0"})
        r = p.plan_env(dev, [{"key": "SOME_API_TOKEN", "value": "p"}])
        copied = {a["key"] for a in r["actions"]}
        self.assertEqual(copied, {"LEARNHOUSE_GOOGLE_CLIENT_SECRET", "NEXT_PUBLIC_TURNSTILE_SITE_KEY", "PLAIN"})
        self.assertIn("NEXTAUTH_SECRET", r["manual"])
        self.assertIn("REDIS_X", r["manual"])
        self.assertNotIn("SOME_API_TOKEN", r["manual"])  # exists on prod: left alone

    def test_redact(self):
        out, names = p.redact_compose("      - 'A_SECRET=abc'\n      - 'B_SECRET=${B_SECRET:-}'\n      - 'C=1'")
        self.assertEqual(names, ["A_SECRET"])
        self.assertNotIn("abc", out)
        self.assertIn("${B_SECRET:-}", out)


class Compose(unittest.TestCase):
    def test_insert_positions(self):
        new, added, manual = p.compose_insert(DEV, PROD)
        self.assertEqual(added, [("app", "NEW1"), ("app", "NEW2")])
        env = [v for v, _ in p.parse_env_lines(new)["app"]]
        self.assertEqual(env, ["A", "B", "NEW1", "C", "NEW2"])
        self.assertIn("#prod", new)  # build ref untouched
        self.assertNotIn("#dev", new)

    def test_only_added_lines_differ(self):
        new, _, _m = p.compose_insert(DEV, PROD)
        self.assertEqual(set(PROD.splitlines()) - set(new.splitlines()), set())
        self.assertEqual(len(new.splitlines()) - len(PROD.splitlines()), 2)

    def test_idempotent(self):
        new, _, _m = p.compose_insert(DEV, PROD)
        again, added, _m = p.compose_insert(DEV, new)
        self.assertEqual(added, [])
        self.assertEqual(again, new)


class Org(unittest.TestCase):
    def test_diff_ignores_ids_and_dates(self):
        dev = {"id": 1, "name": "A", "creation_date": "x", "config": {"config": {"customization": {"general": {"watermark": False}}}}}
        prod = {"id": 9, "name": "A", "creation_date": "y", "config": {"config": {"customization": {"general": {"watermark": True}}}}}
        d = p.org_diff(dev, prod)
        self.assertEqual([x[0] for x in d], [("config", "config", "customization", "general", "watermark")])

    def test_diff_missing_and_lists(self):
        d = p.org_diff({"links": {"a": "1"}, "x": [1, 2]}, {"x": [1]})
        self.assertEqual({x[0] for x in d}, {("links", "a"), ("x",)})

    def test_clean_rewrites_host(self):
        self.assertEqual(p.clean_org({"u": "https://ilm-dev.mkausa.org", "id": 1}), {"u": "https://ilm.mkausa.org"})

    def test_plan_ops(self):
        dev = {"links": {"a": "b"}, "config": {"config": {
            "customization": {"general": {"watermark": False, "favicon_image": "f.png"}, "menu": {"items": [1]}},
            "admin_toggles": {"ai": {"disabled": False, "copilot_enabled": False}, "security": {"require_2fa": True}}}}}
        prod = {"links": {}, "config": {"config": {
            "customization": {"general": {"watermark": True, "favicon_image": "g.png"}, "menu": {"items": []}},
            "admin_toggles": {"ai": {"disabled": False, "copilot_enabled": True}, "security": {"require_2fa": False}}}}}
        diff = p.org_diff(p.clean_org(dev), p.clean_org(prod))
        ops, manual, images = p.plan_org_ops(diff, dev, prod)
        by = {o["label"]: o for o in ops}
        self.assertEqual(by["general.watermark"]["query"], {"watermark_enabled": "false"})
        self.assertEqual(by["admin_toggles.ai"]["query"], {"ai_enabled": "true", "copilot_enabled": "false"})
        self.assertEqual(by["customization.menu"]["json"], {"items": [1]})
        self.assertEqual(images, [("config", "config", "customization", "general", "favicon_image")])
        self.assertEqual(manual, [("config", "config", "admin_toggles", "security", "require_2fa")])

    def test_media_url(self):
        self.assertEqual(p.media_url("https://h", "org_1", "logos", "f.png"), "https://h/content/orgs/org_1/logos/f.png")


if __name__ == "__main__":
    unittest.main()

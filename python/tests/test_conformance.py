"""Runs every case of every fixture file in sdk/conformance (contracts §8.6)."""
import glob
import io
import json
import math
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SDK = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(SDK, "python", "src"))
sys.path.insert(0, os.path.join(SDK, "testing"))

from esr import SettingsError  # noqa: E402
from esr._core import Invalid, coerce, parse_dotenv, variable_name  # noqa: E402
from esr._settings import _MISSING, Declaration, FieldSpec, load  # noqa: E402
from fake_agent import FakeAgent  # noqa: E402

FIXTURES = os.environ.get("ESR_CONFORMANCE_DIR") or os.path.join(SDK, "conformance")


def cases(suite):
    files = sorted(glob.glob(os.path.join(FIXTURES, suite, "*.json")))
    assert files, f"no fixture files in {FIXTURES}/{suite}"
    out = []
    for path in files:
        with open(path, encoding="utf-8") as f:
            out.extend(json.load(f))
    assert out
    return out


def same(a, b):
    """Equal including types (1 is not 1.0 is not True)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, float):
        return a == b and math.copysign(1, a) == math.copysign(1, b)
    return a == b


def declaration(d):
    return Declaration(d["project"], d["version"], tuple(
        FieldSpec(f["name"], f["type"], f.get("variable") or variable_name(f["name"]),
                  f["default"] if "default" in f else _MISSING) for f in d["fields"]))


class Conformance(unittest.TestCase):
    def test_dotenv(self):
        for case in cases("dotenv"):
            with self.subTest(case["name"]):
                values, invalid = parse_dotenv(case["input"])
                self.assertEqual(values, case["expect"]["values"])
                self.assertEqual(invalid, case["expect"]["invalid_lines"])

    def test_coerce(self):
        for case in cases("coerce"):
            with self.subTest(case["name"]):
                try:
                    got = coerce(case["type"], case["input"])
                except Invalid:
                    self.assertEqual(case["expect"], {"error": "invalid"})
                    continue
                self.assertIn("value", case["expect"], "expected invalid")
                want = case["expect"]["value"]
                self.assertTrue(same(got, want), (got, want))

    def test_names(self):
        for case in cases("names"):
            with self.subTest(case["field"]):
                self.assertEqual(variable_name(case["field"]), case["variable"])

    def test_settings(self):
        for case in cases("settings"):
            with self.subTest(case["name"]):
                self.run_settings(case)

    def run_settings(self, case):
        expect = case["expect"]
        with tempfile.TemporaryDirectory(prefix="esr") as tmp:
            sock = os.path.join(tmp, "agent.sock")
            agent = None
            if case["agent"] is not None:
                agent = FakeAgent(case["agent"])
                agent.listen_unix(sock)
            environ = dict(case["environ"])
            environ["ESR_AGENT_SOCK"] = sock
            environ["ESR_ENV_FILE"] = os.path.join(tmp, ".env")
            if case["dotenv"] is not None:
                with open(environ["ESR_ENV_FILE"], "w", encoding="utf-8", newline="") as f:
                    f.write(case["dotenv"])
            stderr = io.StringIO()
            decl = declaration(case["declaration"])
            try:
                try:
                    values = load(decl, environ, stderr=stderr)
                    error = None
                except SettingsError as e:
                    values, error = None, e
            finally:
                if agent is not None:
                    agent.close()
            resolves = agent.of("/v1/resolve") if agent else []
            reports = agent.of("/v1/overrides") if agent else []
            warnings = [l for l in stderr.getvalue().splitlines() if l.startswith("esr: warning: secret ")]

            self.assertEqual(len(resolves), expect["agent_requests"])
            for r in resolves:
                self.assertEqual(r["method"], "POST")
                self.assertEqual(r["body"], {"project": decl.project, "version": decl.version})
                self.assertEqual(r["host"], "esr-agent")

            if "error" in expect:
                self.assertIsNotNone(error, "expected an error")
                self.assertEqual(error.code, expect["error"]["code"])
                self.assertEqual(error.missing, expect["error"].get("missing", []))
                self.assertEqual(error.invalid, expect["error"].get("invalid", []))
                self.assertEqual(warnings, [])
                self.assertEqual(reports, [])
                self.check_message(case, decl, error)
                return
            if error is not None:
                self.fail(f"unexpected error {error.code}: {error}")
            self.assertEqual(sorted(values), sorted(expect["values"]))
            for name, want in expect["values"].items():
                self.assertTrue(same(values[name], want), (name, type(values[name])))
            # one warning per overridden secret, naming its source, and one report with the names
            dotenv_values = parse_dotenv(case["dotenv"])[0] if case["dotenv"] is not None else {}
            want_warnings = []
            for name in expect["secret_overrides"]:
                source = "the environment" if name in case["environ"] else ".env"
                self.assertTrue(name in case["environ"] or name in dotenv_values)
                want_warnings.append(f"esr: warning: secret {name} is overridden by {source}")
            self.assertEqual(warnings, want_warnings)
            if expect["secret_overrides"]:
                self.assertEqual(len(reports), 1)
                self.assertEqual(reports[0]["body"], {"project": decl.project, "version": decl.version,
                                                      "fields": expect["secret_overrides"]})
            else:
                self.assertEqual(reports, [])

    def check_message(self, case, decl, error):
        """§8.5 'message must contain'; and never a value."""
        message, code = str(error), error.code
        if code in ("agent_unavailable", "not_signed_in"):
            self.assertIn("run `esr login`", message.replace("Run `esr login`", "run `esr login`"))
        if code in ("forbidden", "not_found", "version_mismatch"):
            self.assertIn(f'"{decl.project}"', message)
            self.assertIn(f'"{decl.version}"', message)
        if code == "forbidden":
            self.assertIn('environment "development"', message)  # the fake agent's /v1/status
        if code == "agent_error":
            self.assertIn(f"status {case['agent']['status']}", message)
            body = case["agent"].get("body")
            err = body.get("error") if isinstance(body, dict) else None
            agent_code = err.get("code") if isinstance(err, dict) else None
            self.assertIn(f'code "{agent_code}"' if isinstance(agent_code, str) and case["agent"]["status"] != 200
                          else "code", message)
        if code == "invalid_settings":
            for name in error.missing + error.invalid:
                self.assertIn(name, message)
            body = case["agent"]["body"] if case["agent"] and case["environ"].get("ESR_OFFLINE") != "1" else {}
            own = set(body.get("missing_user_values") or []) & set(error.missing)
            self.assertEqual("your own value" in message, bool(own))
        body = (case["agent"] or {}).get("body")
        agent_values = body.get("values") if isinstance(body, dict) else None
        values = [v["value"] for v in agent_values if isinstance(v, dict) and isinstance(v.get("value"), str)] \
            if isinstance(agent_values, list) else []
        for secret in values + list(case["environ"].values()):
            if len(secret) >= 5 and secret not in (decl.project, decl.version) and not secret.endswith(".sock"):
                self.assertNotIn(secret, message)


if __name__ == "__main__":
    unittest.main()

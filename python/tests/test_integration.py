"""The library against a fake agent over a real Unix socket and over TCP with
a link token (contracts §7.1, §7.2), plus the parts of §8 the shared fixtures
cannot express: agent discovery, the .env location, warnings, messages."""
import io
import os
import socket
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SDK = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(SDK, "python", "src"))
sys.path.insert(0, os.path.join(SDK, "testing"))

from esr import BaseSettings, Json, SettingsError, field  # noqa: E402
from esr._settings import Declaration, FieldSpec, load  # noqa: E402
from fake_agent import FakeAgent  # noqa: E402

SECRET = "postgres://server-secret/db"


def answer(*values, missing_user_values=()):
    return {"status": 200, "body": {"project": "shop", "version": "main", "environment": "development",
                                    "values": [{"name": n, "value": v, "kind": k, "env_inject": False} for n, v, k in values],
                                    "missing_user_values": list(missing_user_values)}}


BASE = answer(("DATABASE_URL", SECRET, "secret"), ("DEBUG", "true", "config"), ("WORKERS", "8", "config"))
DECL = Declaration("shop", "main", (FieldSpec("database_url", "str", "DATABASE_URL"),
                                    FieldSpec("debug", "bool", "DEBUG", False), FieldSpec("workers", "int", "WORKERS", 2)))


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="esr")
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        self.sock = os.path.join(self.dir, "agent.sock")
        self.stderr = io.StringIO()

    def agent(self, response=BASE, **kw):
        a = FakeAgent(response, **kw)
        self.addCleanup(a.close)
        return a

    def load(self, environ, decl=DECL, cwd=None):
        environ = dict(environ)
        environ.setdefault("ESR_ENV_FILE", "")
        return load(decl, environ, stderr=self.stderr, cwd=cwd)

    def fails(self, environ, code, decl=DECL):
        with self.assertRaises(SettingsError) as cm:
            self.load(environ, decl)
        self.assertEqual(cm.exception.code, code)
        self.assertNotIn(SECRET, str(cm.exception))
        return str(cm.exception)


class Channel(Case):
    def test_unix_socket(self):
        a = self.agent()
        a.listen_unix(self.sock)
        values = self.load({"ESR_AGENT_SOCK": self.sock})
        self.assertEqual(values, {"database_url": SECRET, "debug": True, "workers": 8})
        (r,) = a.requests
        self.assertEqual((r["transport"], r["method"], r["path"]), ("unix", "POST", "/v1/resolve"))
        self.assertEqual(r["body"], {"project": "shop", "version": "main"})
        self.assertEqual(r["host"], "esr-agent")
        self.assertEqual(r["content_type"], "application/json")
        self.assertIsNone(r["authorization"])
        self.assertEqual(self.stderr.getvalue(), "")

    def test_default_socket_in_home(self):
        a = self.agent()
        a.listen_unix(os.path.join(self.dir, ".esr", "agent.sock"))
        self.assertEqual(self.load({"HOME": self.dir})["workers"], 8)
        self.assertEqual(a.count("/v1/resolve"), 1)

    def test_tcp_with_link_token(self):
        a = self.agent()
        port = a.listen_tcp(token="esrl_good")
        env = {"ESR_AGENT_URL": f"http://127.0.0.1:{port}", "ESR_AGENT_TOKEN": "esrl_good", "DATABASE_URL": "local"}
        values = self.load(env)
        self.assertEqual(values["database_url"], "local")
        resolve, report = a.requests
        self.assertEqual((resolve["transport"], resolve["path"], resolve["authorization"]), ("tcp", "/v1/resolve", "Bearer esrl_good"))
        self.assertEqual(resolve["host"], f"127.0.0.1:{port}")
        self.assertEqual((report["path"], report["authorization"]), ("/v1/overrides", "Bearer esrl_good"))
        self.assertEqual(report["body"], {"project": "shop", "version": "main", "fields": ["DATABASE_URL"]})

    def test_tcp_url_with_trailing_slash(self):
        a = self.agent()
        port = a.listen_tcp(token="t")
        self.load({"ESR_AGENT_URL": f"http://localhost:{port}/", "ESR_AGENT_TOKEN": "t"})
        self.assertEqual(a.requests[0]["path"], "/v1/resolve")

    def test_tcp_wrong_or_missing_token(self):
        a = self.agent()
        port = a.listen_tcp(token="esrl_good")
        for env in ({"ESR_AGENT_TOKEN": "esrl_bad"}, {}, {"ESR_AGENT_TOKEN": ""}):
            env["ESR_AGENT_URL"] = f"http://127.0.0.1:{port}"
            message = self.fails(env, "agent_error")
            self.assertIn("status 401", message)
            self.assertIn('code "invalid_link_token"', message)
            self.assertIn("ESR_AGENT_TOKEN", message)
            self.assertIn("`esr link`", message)
            self.assertNotIn("esrl_bad", message)

    def test_socket_variable_wins_over_url(self):
        a, b = self.agent(), self.agent()
        a.listen_unix(self.sock)
        port = b.listen_tcp()
        self.load({"ESR_AGENT_SOCK": self.sock, "ESR_AGENT_URL": f"http://127.0.0.1:{port}", "ESR_AGENT_TOKEN": "esrl_test"})
        self.assertEqual((a.count("/v1/resolve"), b.count("/v1/resolve")), (1, 0))

    def test_url_wins_over_default_socket_and_empty_variables_are_unset(self):
        a, b = self.agent(), self.agent()
        a.listen_unix(os.path.join(self.dir, ".esr", "agent.sock"))
        port = b.listen_tcp()
        self.load({"HOME": self.dir, "ESR_AGENT_SOCK": "", "ESR_AGENT_URL": f"http://127.0.0.1:{port}", "ESR_AGENT_TOKEN": "esrl_test"})
        self.assertEqual((a.count("/v1/resolve"), b.count("/v1/resolve")), (0, 1))
        self.load({"HOME": self.dir, "ESR_AGENT_SOCK": "", "ESR_AGENT_URL": ""})
        self.assertEqual(a.count("/v1/resolve"), 1)

    def test_no_agent(self):
        message = self.fails({"ESR_AGENT_SOCK": self.sock}, "agent_unavailable")
        self.assertIn("`esr login`", message)
        self.assertIn("esr run -- ", message)
        self.assertIn(self.sock, message)
        # a socket file nobody listens on
        s = socket.socket(socket.AF_UNIX)
        s.bind(self.sock)
        s.close()
        self.assertIn("`esr login`", self.fails({"ESR_AGENT_SOCK": self.sock}, "agent_unavailable"))

    def test_no_agent_over_tcp(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        message = self.fails({"ESR_AGENT_URL": f"http://127.0.0.1:{port}", "ESR_AGENT_TOKEN": "esrl_secret_token"}, "agent_unavailable")
        self.assertIn("`esr login`", message)
        self.assertIn("`esr link`", message)
        self.assertNotIn("esrl_secret_token", message)

    def test_bad_agent_url(self):
        for url in ("https://host:7377", "host:7377", "http://", "http://host:port", "ftp://host"):
            message = self.fails({"ESR_AGENT_URL": url}, "agent_unavailable")
            self.assertIn("ESR_AGENT_URL", message)

    def test_garbage_answer(self):
        for raw in ("", "hello\r\n\r\n", "HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n{"):
            a = self.agent({"raw": raw})
            a.listen_unix(self.sock)
            message = self.fails({"ESR_AGENT_SOCK": self.sock}, "agent_error")
            self.assertIn("status none", message)
            a.close()

    def test_answer_that_is_not_json(self):
        a = self.agent({"raw": "HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nnope"})
        a.listen_unix(self.sock)
        self.assertIn("status 200", self.fails({"ESR_AGENT_SOCK": self.sock}, "agent_error"))
        a.close()
        b = self.agent({"raw": "HTTP/1.1 502 Bad Gateway\r\nContent-Length: 11\r\nConnection: close\r\n\r\n<html></h1>"})
        b.listen_unix(self.sock)
        message = self.fails({"ESR_AGENT_SOCK": self.sock}, "agent_error")
        self.assertIn("status 502", message)
        self.assertIn("code none", message)

    def test_forbidden_names_the_environment(self):
        a = self.agent({"status": 403, "body": {"error": {"code": "forbidden", "message": "forbidden"}}}, environment="staging")
        a.listen_unix(self.sock)
        message = self.fails({"ESR_AGENT_SOCK": self.sock}, "forbidden")
        for part in ('project "shop"', 'version "main"', 'environment "staging"', "admin"):
            self.assertIn(part, message)

    def test_agent_messages_are_bounded_and_single_line(self):
        a = self.agent({"status": 500, "body": {"error": {"code": "internal", "message": "boom\n" + "x" * 5000}}})
        a.listen_unix(self.sock)
        message = self.fails({"ESR_AGENT_SOCK": self.sock}, "agent_error")
        self.assertIn('status 500, code "internal"', message)
        self.assertLess(len(message), 600)
        self.assertNotIn("\n", message)


class Overrides(Case):
    def test_warning_and_report_have_names_only(self):
        a = self.agent(answer(("DATABASE_URL", SECRET, "secret"), ("API_KEY", "esrp_token.value", "provider_token"),
                              ("DEBUG", "true", "config")))
        a.listen_unix(self.sock)
        env_file = os.path.join(self.dir, "my.env")
        with open(env_file, "w") as f:
            f.write("DATABASE_URL=postgres://local-override/db\nDEBUG=false\n")
        decl = Declaration("shop", "main", (FieldSpec("database_url", "str", "DATABASE_URL"),
                                            FieldSpec("api_key", "str", "API_KEY"), FieldSpec("debug", "bool", "DEBUG")))
        values = self.load({"ESR_AGENT_SOCK": self.sock, "ESR_ENV_FILE": env_file, "API_KEY": "sk-real-key"}, decl)
        self.assertEqual(values, {"database_url": "postgres://local-override/db", "api_key": "sk-real-key", "debug": False})
        self.assertEqual(self.stderr.getvalue(), "esr: warning: secret API_KEY is overridden by the environment\n"
                                                 "esr: warning: secret DATABASE_URL is overridden by .env\n")
        (report,) = a.of("/v1/overrides")
        self.assertEqual(report["body"], {"project": "shop", "version": "main", "fields": ["API_KEY", "DATABASE_URL"]})
        everything = self.stderr.getvalue() + repr(a.requests)
        for value in (SECRET, "local-override", "sk-real-key", "esrp_token.value"):
            self.assertNotIn(value, everything)

    def test_a_failing_report_is_ignored(self):
        a = self.agent(overrides_status=500)
        a.listen_unix(self.sock)
        self.assertEqual(self.load({"ESR_AGENT_SOCK": self.sock, "DATABASE_URL": "x"})["database_url"], "x")
        self.assertEqual(a.count("/v1/overrides"), 1)


    def test_a_hanging_report_is_given_up_after_two_seconds(self):
        a = self.agent(overrides_status=0)
        a.listen_unix(self.sock)
        start = time.monotonic()
        self.assertEqual(self.load({"ESR_AGENT_SOCK": self.sock, "DATABASE_URL": "x"})["database_url"], "x")
        self.assertTrue(1.5 < time.monotonic() - start < 8, time.monotonic() - start)
        self.assertEqual(a.count("/v1/overrides"), 1)


class DotenvFile(Case):
    def setUp(self):
        super().setUp()
        self.agent().listen_unix(self.sock)
        self.env = {"ESR_AGENT_SOCK": self.sock}

    def write(self, name, text):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(text)

    def workers(self, environ, decl=DECL):
        return load(decl, environ, stderr=self.stderr, cwd=self.dir)["workers"]

    def test_default_is_dotenv_in_the_working_directory(self):
        self.write(".env", "WORKERS=3\n")
        self.assertEqual(self.workers(self.env), 3)

    def test_parent_directories_are_not_searched(self):
        self.write(".env", "WORKERS=3\n")
        sub = os.path.join(self.dir, "sub")
        os.mkdir(sub)
        self.assertEqual(load(DECL, self.env, stderr=self.stderr, cwd=sub)["workers"], 8)

    def test_declared_path_and_variable(self):
        self.write(".env", "WORKERS=3\n")
        self.write("other.env", "WORKERS=4\n")
        self.write("third.env", "WORKERS=5\n")
        declared = Declaration(DECL.project, DECL.version, DECL.fields, env_file="other.env")
        self.assertEqual(self.workers(self.env, declared), 4)
        self.assertEqual(self.workers({**self.env, "ESR_ENV_FILE": os.path.join(self.dir, "third.env")}, declared), 5)
        self.assertEqual(self.workers({**self.env, "ESR_ENV_FILE": ""}, declared), 8)  # empty disables the file
        self.assertEqual(self.workers({**self.env, "ESR_ENV_FILE": ""}), 8)
        self.assertEqual(self.workers({**self.env, "ESR_ENV_FILE": "missing.env"}), 8)  # a missing file is fine

    def test_invalid_lines_warn_without_content(self):
        self.write(".env", "WORKERS=3\nthis is bad secret-text\n\nX=\"unterminated secret-text\n")
        self.assertEqual(self.workers(self.env), 3)
        self.assertEqual(self.stderr.getvalue(), "esr: warning: .env line 2 is not valid and was ignored\n"
                                                 "esr: warning: .env line 4 is not valid and was ignored\n")

    def test_unreadable_file_warns(self):
        os.mkdir(os.path.join(self.dir, ".env"))
        self.assertEqual(self.workers(self.env), 8)
        self.assertIn("esr: warning: .env file", self.stderr.getvalue())
        self.assertIn("could not be read and was ignored", self.stderr.getvalue())

    def test_bom_crlf_and_invalid_utf8(self):
        with open(os.path.join(self.dir, ".env"), "wb") as f:
            f.write(b"\xef\xbb\xbfWORKERS=6\r\nDATABASE_URL=a\xffb\r\n")
        values = load(DECL, self.env, stderr=self.stderr, cwd=self.dir)
        self.assertEqual((values["workers"], values["database_url"]), (6, "a\ufffdb"))


class Messages(Case):
    def test_invalid_settings_lists_everything(self):
        a = self.agent(answer(("WORKERS", "many-secret-workers", "secret"), missing_user_values=["STRIPE_KEY"]))
        a.listen_unix(self.sock)
        decl = Declaration("shop", "main", (
            FieldSpec("workers", "int", "WORKERS"), FieldSpec("stripe_key", "str", "STRIPE_KEY"),
            FieldSpec("zeta", "str", "ZETA"), FieldSpec("alpha", "str", "ALPHA"), FieldSpec("debug", "bool", "DEBUG")))
        with self.assertRaises(SettingsError) as cm:
            self.load({"ESR_AGENT_SOCK": self.sock, "DEBUG": "maybe-secret"}, decl)
        e = cm.exception
        self.assertEqual((e.code, e.missing, e.invalid), ("invalid_settings", ["ALPHA", "STRIPE_KEY", "ZETA"], ["DEBUG", "WORKERS"]))
        message = str(e)
        self.assertIn("missing: ALPHA, ZETA", message)
        self.assertIn("your own value is needed: STRIPE_KEY", message)
        self.assertIn("invalid: DEBUG (expected bool), WORKERS (expected int)", message)
        self.assertIn('project "shop", version "main"', message)
        self.assertNotIn("many-secret-workers", message)
        self.assertNotIn("maybe-secret", message)

    def test_offline_never_connects(self):
        a = self.agent()
        a.listen_unix(self.sock)
        values = self.load({"ESR_AGENT_SOCK": self.sock, "ESR_OFFLINE": "1", "DATABASE_URL": "sqlite://"})
        self.assertEqual(values, {"database_url": "sqlite://", "debug": False, "workers": 2})
        self.assertEqual(a.requests, [])


class Idiom(Case):
    """The declaration idiom: BaseSettings."""

    def environ(self, **extra):
        a = self.agent(answer(("DATABASE_URL", SECRET, "secret"), ("DEBUG", "yes", "config"), ("HOSTS", "a, b", "config"),
                              ("SERVICE_TOKEN", "tok", "secret"), ("FLAGS", '{"beta": true}', "config"), ("RATIO", "0.5", "config")))
        a.listen_unix(self.sock)
        return mock.patch.dict(os.environ, {"ESR_AGENT_SOCK": self.sock, "ESR_ENV_FILE": "", **extra}, clear=True)

    def test_declaration_and_load(self):
        class Settings(BaseSettings, project="shop", version="main"):
            database_url: str
            debug: bool = False
            hosts: list[str] = []
            token: str = field(variable="SERVICE_TOKEN")
            flags: Json = None
            limits: dict[str, int] = {"a": 1}
            ratio: float | None = None
            retries: int = field(default=3, variable="HTTP_RETRIES")
            tags: list = field(default=["x"])
            _private: int = 0

            def dsn(self) -> str:
                return self.database_url + "?x"

        decl = Settings.__esr_declaration__
        self.assertEqual([(f.name, f.type, f.variable, f.has_default) for f in decl.fields], [
            ("database_url", "str", "DATABASE_URL", False), ("debug", "bool", "DEBUG", True),
            ("hosts", "list[str]", "HOSTS", True), ("token", "str", "SERVICE_TOKEN", False),
            ("flags", "json", "FLAGS", True), ("limits", "json", "LIMITS", True), ("ratio", "float", "RATIO", True),
            ("retries", "int", "HTTP_RETRIES", True), ("tags", "list[str]", "TAGS", True)])
        with self.environ():
            s = Settings()
            t = Settings()
        self.assertEqual((s.database_url, s.debug, s.hosts, s.token, s.flags, s.limits, s.ratio, s.retries, s.tags),
                         (SECRET, True, ["a", "b"], "tok", {"beta": True}, {"a": 1}, 0.5, 3, ["x"]))
        self.assertEqual(s.dsn(), SECRET + "?x")
        s.limits["b"] = 2  # defaults are copied per instance
        self.assertEqual(t.limits, {"a": 1})
        with self.assertRaises(AttributeError):
            s.debug = False
        with self.assertRaises(AttributeError):
            del s.debug
        self.assertNotIn(SECRET, repr(s))
        self.assertIn("database_url", repr(s))
        self.assertIn("'shop'", repr(s))

    def test_inheritance(self):
        class Base(BaseSettings, project="shop", version="main"):
            database_url: str

        class Child(Base, version="next"):
            debug: bool = False

        self.assertEqual((Child.__esr_declaration__.project, Child.__esr_declaration__.version), ("shop", "next"))
        self.assertEqual([f.name for f in Child.__esr_declaration__.fields], ["database_url", "debug"])
        self.assertEqual([f.name for f in Base.__esr_declaration__.fields], ["database_url"])

    def test_fail_fast(self):
        class Settings(BaseSettings, project="shop", version="main"):
            missing_one: str
            debug: int

        with self.environ():
            with self.assertRaises(SettingsError) as cm:
                Settings()
        self.assertEqual((cm.exception.code, cm.exception.missing, cm.exception.invalid), ("invalid_settings", ["MISSING_ONE"], ["DEBUG"]))

    def test_declaration_errors(self):
        with self.assertRaises(TypeError):
            class NoProject(BaseSettings, version="main"):
                a: str
        with self.assertRaises(TypeError):
            class NoVersion(BaseSettings, project="shop"):
                a: str
        with self.assertRaises(TypeError):
            class BadType(BaseSettings, project="shop", version="main"):
                a: bytes
        with self.assertRaises(TypeError):
            class BadUnion(BaseSettings, project="shop", version="main"):
                a: int | str
        with self.assertRaises(TypeError):
            field(variable="")
        with self.assertRaises(TypeError):
            BaseSettings()


if __name__ == "__main__":
    unittest.main()

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import dm_wakeup as w


def msg(n, direction="in", kind="text"):
    return dict(seq=str(n), direction=direction, kind=kind, text="PRIVATE MESSAGE")


def data(*items, cursor=None):
    return dict(account="assistant", section="thread", peer_uid="22", items=items,
                next_cursor=cursor)


class TestWake(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, B2L_WAKE_HOURLY_LIMIT="12", B2L_WAKE_DAILY_LIMIT="60"))
        os.environ.pop("B2L_WAKE_COOLDOWN_SECONDS", None)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.send = Mock()
        self.read = Mock(return_value=data(msg(8)))
        self.assertEqual(self.step(0), "baseline")
        self.send.assert_not_called()

    def step(self, dt):
        return w.tick(self.db, (10, 22), 10000 + dt, self.read, self.send)

    def test_burst_restart_and_cooldown(self):
        self.read.return_value = data(msg(10), msg(9))
        self.assertEqual(self.step(60), "signalled")
        self.read.return_value = data(msg(11))
        self.assertEqual(self.step(119), "waiting")
        self.assertEqual(self.step(120), "signalled")
        self.assertEqual(self.step(180), "quiet")
        self.assertEqual(self.send.call_count, 2)
        self.assertNotIn("PRIVATE", " ".join(self.db.iterdump()))

    def test_configured_cooldown(self):
        self.read.return_value = data(msg(9))
        self.assertEqual(self.step(60), "signalled")
        self.read.return_value = data(msg(10))
        with patch.dict(os.environ, B2L_WAKE_COOLDOWN_SECONDS="90"):
            self.assertEqual(self.step(149), "waiting")
            self.assertEqual(self.step(150), "signalled")
        with patch.dict(os.environ, B2L_WAKE_COOLDOWN_SECONDS="-1"), self.assertRaises(ValueError):
            self.step(300)
        self.assertEqual(self.send.call_count, 2)

    def test_outbound_or_recalled(self):
        self.read.return_value = data(msg(11, "out"), msg(10, kind="unavailable"),
                                      msg(9, kind="notification"), msg(8))
        self.assertEqual(self.step(1), "quiet")
        self.send.assert_not_called()

    def test_pagination(self):
        self.read.side_effect = [data(msg(30, "out"), cursor="older"), data(msg(9), msg(8))]
        self.assertEqual(self.step(60), "signalled")
        self.read.assert_called_with(22, "older")

    def test_retry_same_signal(self):
        self.read.return_value = data(msg(10))
        self.send.side_effect = [TimeoutError(), None]
        with self.assertRaises(TimeoutError):
            self.step(60)
        self.assertEqual(self.step(120), "waiting")
        self.assertEqual(self.step(180), "signalled")
        self.assertEqual(self.send.call_args_list[0], self.send.call_args_list[1])

    def test_read_failure_does_not_eat_message(self):
        self.read.side_effect = [ValueError(), data(msg(9))]
        with self.assertRaises(ValueError):
            self.step(60)
        self.assertEqual(self.step(300), "signalled")

    def test_disabled(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(w, "identity") as get, \
                patch("sys.argv", ["dm_wakeup.py"]):
            with redirect_stdout(StringIO()) as output:
                w.main()
            self.assertEqual(output.getvalue().strip(), "disabled")
            get.assert_not_called()

    def test_binding_mismatch(self):
        with patch.dict(os.environ, B2L_INBOX_ACCOUNTS="assistant", B2L_OWNER_UID="33"), \
             patch.object(w.profiles, "credentials", return_value=dict(
                 mid=10, owner_mid=22, SESSDATA="fake")) as cred:
            with self.assertRaises(ValueError):
                w.identity()
            cred.assert_called_once_with("assistant")

    def test_scope(self):
        with patch.object(w.subprocess, "run") as run:
            run.return_value = Mock(returncode=0, stdout=json.dumps(data() | {"account":"owner"}))
            with self.assertRaises(ValueError):
                w.page(22, "")
            job = json.loads(run.call_args.kwargs["input"])
            self.assertEqual((job["account"], job["section"], job["peer_uid"]),
                             ("assistant", "thread", "22"))
            self.assertNotIn("CREDENTIALS_DIRECTORY", run.call_args.kwargs["env"])

    def test_mail_only_contains_marker(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,
                B2L_WAKE_FROM="events@example.org", B2L_WAKE_TO="receiver@example.org",
                B2L_WAKE_HOST="smtp.example.org", CREDENTIALS_DIRECTORY=directory), \
                patch.object(w.smtplib, "SMTP_SSL") as smtp:
            Path(directory, "smtp_key").write_text("fake")
            client = smtp.return_value.__enter__.return_value
            client.send_message.return_value = {}
            self.read.return_value = data(msg(12))
            self.send = w.signal
            self.assertEqual(self.step(1), "signalled")
            mail = client.send_message.call_args.args[0]
            self.assertEqual(mail["Subject"], w.SUBJECT)
            self.assertRegex(mail.get_content(), r"^event=[0-9a-f]{32}\s*$")
            self.assertNotIn("PRIVATE", mail.as_string())

    def test_verified_legacy_pair_only(self):
        cred = dict(mid=10, SESSDATA="fake")
        with patch.dict(os.environ, {"B2L_INBOX_ACCOUNTS": "assistant,owner"}, clear=True), \
                patch.object(w.profiles, "credentials", return_value=cred) as get:
            with self.assertRaises(ValueError):
                w.identity()
            for pinned in ("9:22", "10:10", "10:0", "22", "10:22:7"):
                os.environ["B2L_WAKE_PAIR"] = pinned
                with self.assertRaises(ValueError):
                    w.identity()
            os.environ["B2L_WAKE_PAIR"] = "10:22"
            self.assertEqual(w.identity(), (10, 22))
            cred["owner_mid"] = 23
            with self.assertRaises(ValueError):
                w.identity()
            self.assertTrue(all(call.args == ("assistant",) for call in get.call_args_list))

    def test_inbox_opt_out_precedes_credentials(self):
        with patch.dict(os.environ, B2L_INBOX_ACCOUNTS="owner"), patch.object(w.profiles, "credentials") as get:
            with self.assertRaises(ValueError):
                w.identity()
            get.assert_not_called()

    def test_no_address_or_text_passed_to_child(self):
        with patch.dict(os.environ, B2L_WAKE_TO="private@example.org", B2L_WAKE_HOST="smtp.example.org",
                        CREDENTIALS_DIRECTORY="/private"), patch.object(w.subprocess, "run") as run:
            run.return_value = Mock(returncode=0, stdout=json.dumps(data(msg(10))))
            result = w.page(22, "")
            self.assertEqual(set(result["items"][0]), {"kind", "seq", "direction"})
            self.assertNotIn("PRIVATE", str(result))
            self.assertNotIn("example.org", str(run.call_args))
            self.assertNotIn("CREDENTIALS_DIRECTORY", run.call_args.kwargs["env"])
            run.return_value.stdout = json.dumps(data(msg(11)) | {"peer_uid": "23"})
            with self.assertRaises(ValueError):
                w.page(22, "")

    def test_retry_ignores_new_outbound_message(self):
        self.read.side_effect = [data(msg(10)), data(msg(12, "out"), msg(10))]
        self.send.side_effect = [TimeoutError(), None]
        with self.assertRaises(TimeoutError):
            self.step(60)
        self.assertEqual(self.step(180), "signalled")
        self.assertEqual(self.send.call_args_list[0], self.send.call_args_list[1])

    def test_cursor_cycle_stalls_without_advancing(self):
        self.read.side_effect = [data(msg(i, "out"), cursor=c)
                                 for i, c in [(30, "a"), (29, "b"), (28, "a")]]
        with self.assertRaises(ValueError):
            self.step(60)
        self.assertEqual(self.db.execute("SELECT seq FROM state").fetchone()[0], "8")
        self.send.assert_not_called()

    def test_backoff_maximum_and_reset(self):
        self.read.side_effect = TimeoutError()
        for wait in (120, 240, 480, 960, 1920, 3600, 3600):
            now = self.db.execute("SELECT retry FROM state").fetchone()[0] or 10060
            with self.assertRaises(TimeoutError):
                self.step(now - 10000)
            self.assertEqual(self.db.execute("SELECT retry FROM state").fetchone()[0], now + wait)
        self.read.side_effect = None
        self.assertEqual(self.step(now + wait - 10000), "quiet")
        self.assertEqual(self.db.execute("SELECT failures,retry FROM state").fetchone(), (0, 0))

    def test_empty_credential_never_opens_smtp(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,
                B2L_WAKE_FROM="events@example.org", B2L_WAKE_TO="receiver@example.org",
                B2L_WAKE_HOST="smtp.example.org", CREDENTIALS_DIRECTORY=directory), \
                patch.object(w.smtplib, "SMTP_SSL") as smtp:
            Path(directory, "smtp_key").write_text("")
            with self.assertRaises(ValueError):
                w.signal("0" * 32)
            smtp.assert_not_called()

    def test_read_only_checkpoint(self):
        # --check must never create a baseline or send, even if the regular job is enabled.
        with patch.object(w.sys, "platform", "linux"), patch.object(w, "identity", return_value=(10, 22)), \
                patch.object(w, "page", return_value=data(msg(30))) as page, \
                patch.object(w, "signal") as send, patch.object(w.sqlite3, "connect") as connect, \
                patch.dict(os.environ, B2L_WAKE_ENABLED="1"), patch("sys.argv", ["dm_wakeup.py", "--check"]), \
                patch.object(w.os, "umask"), patch.dict("sys.modules", fcntl=Mock()):
            with redirect_stdout(StringIO()) as output:
                w.main()
            self.assertEqual(output.getvalue().strip(), "assistant thread OK")
            page.assert_called_once_with(22, "")
            send.assert_not_called()
            connect.assert_not_called()

    @unittest.skipUnless(w.sys.platform == "linux", "Linux file locking")
    def test_oneshot_restarts_and_lock(self):
        import fcntl
        output = StringIO()
        with tempfile.TemporaryDirectory() as root, redirect_stdout(output), \
                patch.dict(os.environ, STATE_DIRECTORY=root, B2L_WAKE_ENABLED="1"), \
                patch("sys.argv", ["dm_wakeup.py"]), patch.object(w.os, "umask"), \
                patch.object(w, "identity", return_value=(10, 22)), \
                patch.object(w, "signal") as send, patch.object(w.subprocess, "run") as run:
            with (Path(root) / "lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    w.main()
                run.assert_not_called()
            for dt, items in [(0, [msg(8)]), (60, [msg(11, "out"), msg(10), msg(9)]),
                              (119, []), (120, [msg(11, "out"), msg(10)])]:
                run.return_value = Mock(returncode=0, stdout=json.dumps(data(*items)))
                with patch.object(w.time, "time", return_value=10000 + dt):
                    w.main()
            self.assertEqual(output.getvalue().splitlines(), ["baseline", "signalled", "waiting", "quiet"])
            self.assertEqual(run.call_count, 3)
            send.assert_called_once()
            self.assertNotIn(b"PRIVATE", (Path(root) / "state.sqlite").read_bytes())

    def test_hourly_boundary_and_pending_burst(self):
        with patch.dict(os.environ, B2L_WAKE_HOURLY_LIMIT="2"):
            self.read.return_value = data(msg(10), msg(9))
            self.assertEqual(self.step(60), "signalled")
            self.read.return_value = data(msg(11))
            self.assertEqual(self.step(180), "signalled")
            self.read.return_value = data(msg(12))
            self.assertEqual(self.step(3659), "rate_limited")
            self.assertEqual(self.db.execute("SELECT seq FROM state").fetchone()[0], "11")
            self.read.return_value = data(msg(14, "out"), msg(13), msg(12))
            self.assertEqual(self.step(3660), "signalled")
            self.assertEqual(self.step(3780), "quiet")
            self.assertEqual(self.send.call_count, 3)
            self.assertEqual(self.db.execute("SELECT seq FROM state").fetchone()[0], "14")

    def test_daily_limit_persists_across_processes(self):
        from contextlib import closing
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, B2L_WAKE_DAILY_LIMIT="1"):
            path = Path(directory, "state.sqlite")

            def restart(t, number):
                with closing(sqlite3.connect(path)) as db:
                    return w.tick(db, (10, 22), t, Mock(return_value=data(msg(number))), self.send)

            self.assertEqual(restart(100, 1), "baseline")
            self.assertEqual(restart(200, 2), "signalled")
            self.assertEqual(restart(250, 3), "waiting")
            self.assertEqual(restart(4000, 2), "quiet")
            self.assertEqual(restart(86599, 3), "rate_limited")
            self.assertEqual(restart(86600, 4), "signalled")
            self.assertEqual(self.send.call_count, 2)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT at FROM send_attempts").fetchall(), [(86600,)])

    def test_timeout_reserves_quota_before_retry(self):
        with patch.dict(os.environ, B2L_WAKE_HOURLY_LIMIT="1"):
            self.read.return_value = data(msg(9))
            self.send.side_effect = [TimeoutError(), None]
            with self.assertRaises(TimeoutError):
                self.step(60)
            self.assertEqual(self.step(120), "waiting")
            self.assertEqual(self.step(180), "rate_limited")
            self.assertEqual(self.step(3660), "signalled")
            self.assertEqual(self.send.call_count, 2)
            self.assertEqual(self.send.call_args_list[0], self.send.call_args_list[1])

    def test_invalid_limit_and_zero_cannot_send(self):
        self.read.return_value = data(msg(9))
        for key in ("B2L_WAKE_DAILY_LIMIT", "B2L_WAKE_HOURLY_LIMIT"):
            for bad in ("-1", "1.5", "", "unlimited"):
                with patch.dict(os.environ, {key: bad}), self.assertRaises(ValueError):
                    self.step(60)
            with patch.dict(os.environ, {key: "0"}):
                self.assertEqual(self.step(60), "rate_limited")
        self.send.assert_not_called()
        self.assertEqual(self.db.execute("SELECT seq FROM state").fetchone()[0], "8")
        self.assertEqual(self.step(120), "signalled")

    def test_quota_is_service_wide_and_durable_before_smtp(self):
        from contextlib import closing
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "state.sqlite")
            with closing(sqlite3.connect(path)) as db:
                self.assertTrue(w.reserve_attempt(db, 100, 1, 2))
                with closing(sqlite3.connect(path)) as other:
                    self.assertFalse(w.reserve_attempt(other, 101, 1, 2))
                    self.assertTrue(w.reserve_attempt(other, 3700, 1, 2))
                self.assertFalse(w.reserve_attempt(db, 7400, 1, 2))

    def test_163_envelope_and_protocol(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,
                B2L_WAKE_FROM="test@163.com", B2L_WAKE_USER="test@163.com",
                B2L_WAKE_TO="recipient@gmail.com", B2L_WAKE_HOST="smtp.163.com",
                CREDENTIALS_DIRECTORY=directory), patch.object(w.smtplib, "SMTP_SSL") as smtp:
            Path(directory, "smtp_key").write_text("mock-only")
            client = smtp.return_value.__enter__.return_value
            client.send_message.return_value = {}
            event = "0123456789abcdef0123456789abcdef"
            w.signal(event)
            self.assertEqual(smtp.call_args.args, ("smtp.163.com", 465))
            client.login.assert_called_once_with("test@163.com", "mock-only")
            mail = client.send_message.call_args.args[0]
            self.assertEqual((mail["From"], mail["To"]), ("test@163.com", "recipient@gmail.com"))
            self.assertEqual(mail["Subject"], "[Baiyu-Wakeup] dm-v1")
            self.assertEqual(mail.get_content_type(), "text/plain")
            self.assertEqual(mail.get_content().rstrip("\r\n"), "event=" + event)

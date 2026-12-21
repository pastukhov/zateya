"""Synthetic tests for the deployment envelope and environment transaction."""

import base64
import contextlib
import io
import hashlib
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import textwrap
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "deploy/github/zateya-deploy"
WORKFLOW = ROOT / ".github/workflows/deploy.yml"
SETTINGS = {
    "LLM_API_KEY": """test-api-key- ${literal}# ' " \\ """,
    "VOICE_DEVICE_TOKENS": 'test-device:first\nsecond:another',
    "VOICE_API_KEY": "",
    "ALICE_SKILL_ID": "test-skill",
    "ALICE_ALLOWED_YANDEX_ID": "test-user",
}
IMAGE_SETTINGS = {"IMAGE_SHA256": "a" * 64, "IMAGE_ID": "sha256:" + "c" * 64}
KEY = base64.b64encode(bytes(range(32))).decode()
RUN = "1234-1"
SEQ = "51"
SHA = "b" * 40


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        self.deploy = runpy.run_path(str(HELPER))["main"].__globals__

    def test_workflow_round_trip_and_authentication(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            source = WORKFLOW.read_text().split("<<'PY'\n", 1)[1].split("\n          PY", 1)[0]
            subprocess.run(
                ["/usr/bin/python3", "-c", textwrap.dedent(source)], check=True,
                env={
                    **os.environ, **SETTINGS, **IMAGE_SETTINGS, "GITHUB_OUTPUT": str(output), "DEPLOY_RUN": RUN,
                    "DEPLOY_SEQUENCE": SEQ, "DEPLOY_SHA": SHA, "ZATEYA_DELIVERY_KEY": KEY + "\n",
                },
                capture_output=True,
            )
            envelope, sealed_run = [line.split("=", 1)[1] for line in output.read_text().splitlines()]
        self.assertEqual(sealed_run, RUN)
        self.assertNotIn(SETTINGS["ALICE_SKILL_ID"], envelope)
        decrypt = self.deploy["decrypt_settings"]
        with patch.dict(self.deploy, read_private=lambda *_: KEY.encode() + b"\n"):
            self.assertEqual(decrypt(RUN, SHA, SEQ, envelope), {**SETTINGS, **IMAGE_SETTINGS})
            for args in [
                ("1234-2", SHA, SEQ, envelope), (RUN, "c" * 40, SEQ, envelope),
                (RUN, SHA, "52", envelope), (RUN, SHA, SEQ, "AAAA" + envelope[4:]),
                (RUN, SHA, SEQ, "plaintext"),
            ]:
                with self.subTest(args=args[:3]), self.assertRaises(self.deploy["DeploymentError"]):
                    decrypt(*args)
        with patch.dict(self.deploy, read_private=lambda *_: base64.b64encode(bytes(32))):
            with self.assertRaises(self.deploy["DeploymentError"]):
                decrypt(RUN, SHA, SEQ, envelope)

    def test_replay_after_new_attempt_and_new_sequence(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            watermark = directory / "accepted"
            with patch.dict(
                self.deploy, DELIVERY=directory, WATERMARK=watermark,
                read_private=lambda path, _: path.read_bytes(),
            ):
                accept = self.deploy["accept_run"]
                accept(SEQ, RUN)
                with self.assertRaises(self.deploy["DeploymentError"]):
                    accept(SEQ, RUN)
                accept(SEQ, "1234-2")
                accept("52", "1235-1")
                with self.assertRaises(self.deploy["DeploymentError"]):
                    accept(SEQ, "1234-3")
                self.assertEqual(watermark.read_text(), "52 1\n")
                self.assertEqual(watermark.stat().st_mode & 0o777, 0o600)

    def test_invalid_request_cannot_publish_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / "receipt"
            prior = f"{RUN} {SHA} success\n"
            receipt.write_text(prior)
            with patch.dict(
                self.deploy, RECEIPT=receipt, read_request=lambda _: (RUN, SHA, SEQ, "plaintext")
            ), patch.object(os, "open", side_effect=FileNotFoundError), patch("sys.argv", [str(HELPER)]), \
                contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(self.deploy["main"](), 1)
            self.assertEqual(receipt.read_text(), prior)

    def test_request_accepts_one_header_only(self):
        request = f"{RUN} {SHA} {SEQ} QUJD\n".encode()
        read_request = self.deploy["read_request"]
        self.assertEqual(read_request(io.BytesIO(request)), (RUN, SHA, SEQ, "QUJD"))
        stream = io.BytesIO(request + b"image")
        self.assertEqual(read_request(stream), (RUN, SHA, SEQ, "QUJD"))
        self.assertEqual(stream.read(), b"image")
        for invalid in (b"", request[:-1]):
            with self.assertRaisesRegex(self.deploy["DeploymentError"], "invalid request"):
                read_request(io.BytesIO(invalid))

    def test_archive_checksum(self):
        data = b"synthetic archive"
        receive = self.deploy["receive_archive"]
        with tempfile.TemporaryFile() as archive:
            receive(io.BytesIO(data), archive, hashlib.sha256(data).hexdigest())
            self.assertEqual(archive.read(), data)
        with tempfile.TemporaryFile() as archive:
            with self.assertRaisesRegex(self.deploy["DeploymentError"], "checksum"):
                receive(io.BytesIO(data), archive, "0" * 64)

    def test_fetch_updates_only_to_current_main_by_fast_forward(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            upstream = directory / "upstream"
            checkout = directory / "checkout"

            def git(repo, *args):
                return subprocess.check_output(
                    ["/usr/bin/git", "-C", str(repo), "-c", "user.name=Test",
                     "-c", "user.email=test@example.com", *args],
                    stderr=subprocess.PIPE, text=True,
                ).strip()

            git(directory, "init", "-b", "main", str(upstream))
            git(upstream, "commit", "--allow-empty", "-m", "baseline")
            baseline = git(upstream, "rev-parse", "HEAD")
            git(directory, "clone", str(upstream), str(checkout))
            git(upstream, "commit", "--allow-empty", "-m", "candidate")
            candidate = git(upstream, "rev-parse", "HEAD")
            update = self.deploy["update_checkout"]
            with patch.dict(self.deploy, CHECKOUT=checkout, REMOTE=str(upstream)):
                with self.assertRaisesRegex(self.deploy["DeploymentError"], "differs from GitHub main"):
                    update(baseline)
                self.assertEqual(git(checkout, "rev-parse", "HEAD"), baseline)
                update(candidate)
                self.assertEqual(git(checkout, "rev-parse", "HEAD"), candidate)

                git(checkout, "commit", "--allow-empty", "-m", "local change")
                local = git(checkout, "rev-parse", "HEAD")
                git(upstream, "commit", "--allow-empty", "-m", "next candidate")
                next_candidate = git(upstream, "rev-parse", "HEAD")
                with self.assertRaises(subprocess.CalledProcessError):
                    update(next_candidate)
                self.assertEqual(git(checkout, "rev-parse", "HEAD"), local)

    def test_dotenv_presentation_and_effective_settings(self):
        original = (
            b"# retained\r\nCOMPOSE_PROFILES=alice\r\n"
            b"export LLM_API_KEY : 'old\nmultiline settings' # comment\r\n"
            b'TTS_INSTRUCTIONS="line one\nLLM_API_KEY=just a string"\n'
            b"LLM_API_KEY=remove duplicate\n"
            b"VOICE_BIND_PORT=9999"
        )
        updated = self.deploy["updated_env"](original, SETTINGS)
        self.assertIn(b"# retained\r\nCOMPOSE_PROFILES=alice\r\n", updated)
        self.assertIn(b'TTS_INSTRUCTIONS="line one\nLLM_API_KEY=just a string"\n', updated)
        self.assertNotIn(b"remove duplicate", updated)
        self.assertNotIn(b"multiline settings", updated)
        try:
            subprocess.run(["/usr/bin/docker", "compose", "version"], capture_output=True, check=True)
        except (FileNotFoundError, subprocess.CalledProcessError):
            self.skipTest("Compose unavailable")
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / "synthetic.env"
            env_file.write_bytes(updated)
            env = {**self.deploy["COMMAND_ENV"], "HOME": str(Path.home())}
            with patch.dict(self.deploy, CHECKOUT=ROOT, COMMAND_ENV=env):
                model, settings = self.deploy["config"](env_file)
        self.assertEqual(settings, {key: value.replace("$", "$$") for key, value in SETTINGS.items()})
        self.assertIn("alice-proxy", model["services"])
        self.assertEqual(model["services"]["backend"]["environment"]["VOICE_BIND_PORT"], "9999")

    def test_failed_release_restores_exact_environment_and_reconciles(self):
        original = b"# exact original bytes\r\nLLM_API_KEY=old\r\n"
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            env_file = checkout / ".env"
            env_file.write_bytes(original)
            env_file.chmod(0o600)
            model = {"services": {"backend": {"image": "zateya-voice-gateway:latest", "user": "1000:1000"}}}
            rendered = {key: value.replace("$", "$$") for key, value in SETTINGS.items()}
            operations = []

            def config(path):
                return model, {} if path == env_file else rendered

            def command(*args, **kwargs):
                if args[1] == "load":
                    operations.append("load")
                if args[1] == "run":
                    return b"1000"
                if args[1:3] == ("image", "tag"):
                    operations.append("restore-image")

            def git(*args):
                if args[0] == "symbolic-ref":
                    return "refs/heads/main"
                if args[0] == "status":
                    return ""
                return SHA

            def reconcile(path, proxy_enabled):
                self.assertFalse(proxy_enabled)
                operations.append(path.read_bytes())
                if path.read_bytes() != original:
                    raise self.deploy["ComposeError"]("synthetic readiness failure")

            with patch.dict(
                self.deploy, CHECKOUT=checkout, update_checkout=lambda *_: None, config=config,
                read_private=lambda path, _: path.read_bytes(), command=command, reconcile=reconcile,
                git=git, image_id=lambda _: IMAGE_SETTINGS["IMAGE_ID"], verify_running=lambda *_: None,
            ), self.assertRaises(self.deploy["ComposeError"]):
                with tempfile.NamedTemporaryFile() as archive:
                    self.deploy["deploy"](SHA, {**SETTINGS, **IMAGE_SETTINGS}, archive)
            self.assertEqual(operations, ["load", self.deploy["updated_env"](original, SETTINGS), "restore-image", original])
            self.assertEqual(env_file.read_bytes(), original)
            self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list(checkout.glob(".env.deploy-*")), [])


if __name__ == "__main__":
    unittest.main()

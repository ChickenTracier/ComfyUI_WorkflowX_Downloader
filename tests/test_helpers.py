import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from workflowx_helpers import (Task, ValidationError, expected_install_name, redact_url,
                               sanitized_basename, validate_create, validate_refresh)


def public_resolver(_host, port, **_kwargs):
    return [(2, 1, 6, "", ("93.184.216.34", port))]


class HelpersTest(unittest.TestCase):
    def payload(self):
        return {
            "url": "https://signed.example/models/a?token=secret",
            "model_id": 1, "version_id": 2, "file_id": 3,
            "original_name": "model.safetensors", "install_name": "3-model.safetensors",
            "folder_key": "checkpoints", "size_bytes": 42, "sha256": "a" * 64,
            "client_id": "browser-1",
        }

    def test_validation_and_naming(self):
        value = validate_create(self.payload(), {"checkpoints": {".safetensors"}}, public_resolver)
        self.assertEqual(value["install_name"], expected_install_name(3, "model.safetensors"))
        self.assertEqual(sanitized_basename("my:model.ckpt"), "my_model.ckpt")
        bad = self.payload()
        bad["install_name"] = "3-model.safetensors.safetensors"
        with self.assertRaises(ValidationError):
            validate_create(bad, {"checkpoints": {".safetensors"}}, public_resolver)

    def test_private_and_wrong_extension_rejected(self):
        with self.assertRaises(ValidationError):
            validate_create(self.payload(), {"checkpoints": {".ckpt"}}, public_resolver)
        with self.assertRaises(ValidationError):
            validate_create(self.payload(), {"checkpoints": {".safetensors"}},
                            lambda *_args, **_kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))])

    def test_proxy_fake_ip_download_allowed(self):
        value = validate_create(
            self.payload(), {"checkpoints": {".safetensors"}},
            lambda *_args, **_kwargs: [(2, 1, 6, "", ("198.18.3.116", 443))])
        self.assertEqual(value["url"], self.payload()["url"])

    def test_redaction(self):
        redacted = redact_url("https://user:pass@example.com/file?X-Amz-Signature=secret#token")
        self.assertEqual(redacted, "https://example.com/<redacted>")
        self.assertNotIn("secret", redacted)
        self.assertNotIn("pass", redacted)

    def test_task_serialization_and_refresh_identity(self):
        task = Task("task", 1, 2, 3, "model.safetensors", "3-model.safetensors",
                    "checkpoints", 42, "a" * 64, "browser-1", gid="aria-secret")
        public = task.public()
        self.assertNotIn("gid", public)
        self.assertNotIn("url", public)
        refresh = {"url": self.payload()["url"], "model_id": 1, "version_id": 2,
                   "file_id": 3, "sha256": "A" * 64}
        self.assertEqual(validate_refresh(refresh, task, public_resolver), refresh["url"])
        refresh["file_id"] = 4
        with self.assertRaises(ValidationError):
            validate_refresh(refresh, task, public_resolver)


if __name__ == "__main__":
    unittest.main()

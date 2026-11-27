import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import hub


class HubAuthTests(unittest.TestCase):
    def test_cli_cache_locations_and_token_precedence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            locations = (
                (root / ".cache" / "huggingface" / "token", {}),
                (root / "xdg" / "huggingface" / "token", {"XDG_CACHE_HOME": str(root / "xdg")}),
                (root / "hf" / "token", {"HF_HOME": str(root / "hf")}),
                (root / "explicit", {"HF_TOKEN_PATH": str(root / "explicit")}),
            )
            with patch.dict(os.environ, {"HOME": temp, "USERPROFILE": temp}, clear=True):
                self.assertEqual(hub._access_token(), "")
                for index, (path, env) in enumerate(locations):
                    os.environ.update(env)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(f"test-{index}\n", encoding="utf-8")
                    self.assertEqual(hub._access_token(), f"test-{index}")
                os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
                self.assertEqual(hub._access_token(), "")
                os.environ["HF_TOKEN"] = "explicit-env"
                self.assertEqual(hub._access_token(), "explicit-env")

    def test_saved_token_only_goes_to_hugging_face(self):
        with (patch.object(hub, "_access_token", return_value="fixture"),
              patch.object(hub._OPENER, "open") as call):
            hub._open("https://huggingface.co/test", "test", {})
            request = call.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer fixture")
            handler = hub._HubRedirects()
            same = handler.redirect_request(request, None, 302, "", {}, "https://huggingface.co/file")
            other = handler.redirect_request(request, None, 302, "", {}, "https://storage.example.org/file")
            self.assertEqual(same.get_header("Authorization"), "Bearer fixture")
            self.assertIsNone(other.get_header("Authorization"))


if __name__ == "__main__":
    unittest.main()

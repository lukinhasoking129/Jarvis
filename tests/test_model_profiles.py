"""Offline profile/auth-boundary tests: only temporary JSON, no credential reads."""
import copy
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import model_profiles as profiles


class ProfileValidationTests(unittest.TestCase):
    def local(self, **kwargs):
        return {"preset": "ollama", "model": "human-selected:model", **kwargs}

    def remote(self, **kwargs):
        return {"preset": "openai", "model": "human-selected-model", "allow_cloud": True, **kwargs}

    def test_all_ten_named_presets_have_explicit_state_and_no_selected_model(self):
        presets = profiles.provider_presets()
        self.assertEqual(set(presets), {"ollama", "lmstudio", "llamacpp", "vllm", "openai",
                                      "groq", "deepseek", "mistral", "xai", "openrouter"})
        for name, preset in presets.items():
            with self.subTest(name=name):
                self.assertFalse(preset["allow_cloud"])
                self.assertNotIn("model", preset)
                self.assertEqual(preset["compatible"], not preset["native_api"])
                if preset["cloud"]:
                    self.assertIn("paid", preset["state_label"])
                    self.assertIn("no fallback", preset["state_label"])
                    self.assertTrue(preset["base_url"].startswith("https://"))
                else:
                    self.assertIn("loopback", preset["state_label"])
        presets["ollama"]["base_url"] = "bad"
        self.assertNotEqual(profiles.provider_presets()["ollama"]["base_url"], "bad")

    def test_exact_endpoint_defaults(self):
        expected = {
            "ollama": "http://127.0.0.1:11434", "lmstudio": "http://127.0.0.1:1234/v1",
            "llamacpp": "http://127.0.0.1:8080/v1", "vllm": "http://127.0.0.1:8000/v1",
            "openai": "https://api.openai.com/v1", "groq": "https://api.groq.com/openai/v1",
            "deepseek": "https://api.deepseek.com/v1", "mistral": "https://api.mistral.ai/v1",
            "xai": "https://api.x.ai/v1", "openrouter": "https://openrouter.ai/api/v1",
        }
        self.assertEqual({name: data["base_url"] for name, data in profiles.provider_presets().items()}, expected)

    def test_validation_returns_normalized_copy_without_mutation(self):
        original = self.local(base_url="HTTP://LOCALHOST:11434/")
        before = copy.deepcopy(original)
        validated = profiles.validate_profile(original)
        self.assertEqual(original, before)
        self.assertEqual(validated["base_url"], "http://localhost:11434")
        self.assertEqual(validated["state_label"], profiles.LOCAL_STATE)
        self.assertEqual(profiles.validate_profile(validated), validated)

    def test_model_is_required_human_input_not_auto_selected(self):
        for model in (None, "", " ", " padded", "line\nbreak", 123):
            with self.subTest(model=model), self.assertRaises(ValueError):
                profiles.validate_profile(self.local(model=model))
        with self.assertRaises(ValueError):
            profiles.validate_profile({"preset": "lmstudio"})

    def test_loopback_literals_and_localhost_are_local(self):
        for host in ("localhost", "127.0.0.1", "127.42.5.7", "[::1]", "[::ffff:127.0.0.1]"):
            with self.subTest(host=host):
                result = profiles.validate_profile(self.local(base_url=f"http://{host}:11434"))
                self.assertEqual(result["state_label"], profiles.LOCAL_STATE)
                self.assertFalse(result["allow_cloud"])

    def test_no_hostname_lookalikes_dns_or_private_lan_local_exception(self):
        for host in ("localhost.evil.test", "localhost.", "192.168.1.10", "10.0.0.1",
                     "0.0.0.0", "127.1", "2130706433", "0x7f000001", "[::ffff:192.168.1.1]"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                profiles.validate_profile(self.local(native_api=False, base_url=f"http://{host}:11434/v1"))

    def test_cloud_preset_requires_explicit_human_allow_cloud_even_on_loopback(self):
        for name, preset in profiles.provider_presets().items():
            if preset["cloud"]:
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "explicit human"):
                    profiles.validate_profile({"preset": name, "model": "selected"})
        with self.assertRaisesRegex(ValueError, "explicit human"):
            profiles.validate_profile({"preset": "openai", "model": "selected",
                                       "base_url": "https://localhost/v1"})

    def test_local_compatible_preset_can_use_https_remote_only_after_consent(self):
        data = {"preset": "vllm", "model": "selected", "base_url": "https://inference.example/v1"}
        with self.assertRaisesRegex(ValueError, "explicit human"):
            profiles.validate_profile(data)
        result = profiles.validate_profile({**data, "allow_cloud": True})
        self.assertEqual(result["state_label"], profiles.REMOTE_STATE)

    def test_cloud_https_enforced_after_consent(self):
        for url in ("http://api.example/v1", "ftp://api.example/v1", "file:///tmp/model"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                profiles.validate_profile(self.remote(base_url=url))

    def test_native_api_is_only_local_ollama(self):
        for data in (self.remote(native_api=True), self.local(base_url="https://api.example", allow_cloud=True),
                     {"preset": "lmstudio", "model": "selected", "native_api": True}):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "Native Ollama"):
                profiles.validate_profile(data)

    def test_ollama_compatibility_default_includes_v1(self):
        result = profiles.validate_profile(self.local(native_api=False))
        self.assertEqual(result["base_url"], "http://127.0.0.1:11434/v1")

    def test_embedded_credentials_queries_fragments_and_url_obfuscation_rejected(self):
        urls = ["https://user:SECRET@api.example/v1", "https://user@api.example/v1",
                "https://api.example/v1?api_key=SECRET", "https://api.example/v1?",
                "https://api.example/v1#SECRET", "https://api.example/v1#",
                "https://api.example/%53ECRET", "https://api.example\\@localhost/v1",
                "https://api.example\n/v1", " https://api.example/v1", "https://api.exámple/v1"]
        for url in urls:
            with self.subTest(url=url), self.assertRaises(ValueError) as error:
                profiles.validate_profile(self.remote(base_url=url))
            self.assertNotIn("SECRET", str(error.exception))

    def test_invalid_hosts_ports_and_dot_paths_rejected(self):
        urls = ["//localhost/v1", "http:///v1", "http://[::1", "http://localhost:invalid/v1",
                "http://localhost:65536/v1", "http://localhost:0/v1", "http://localhost:/v1",
                "http://[::1]extra/v1", "http://[127.0.0.1]/v1", "http://localhost:001/v1",
                "http://localhost//v1", "http://localhost/../v1", "http://localhost/./v1",
                "http://-bad.test/v1", "http://bad_.test/v1"]
        for url in urls:
            with self.subTest(url=url), self.assertRaises(ValueError):
                profiles.validate_profile(self.local(native_api=False, base_url=url))

    def test_strict_boolean_flags_no_truthy_cloud_consent(self):
        for flag in ("allow_cloud", "native_api", "trust_env", "follow_redirects"):
            for value in (1, 0, "true", "false", None, []):
                with self.subTest(flag=flag, value=value), self.assertRaises(ValueError):
                    profiles.validate_profile(self.local(**{flag: value}))

    def test_redirects_proxies_and_arbitrary_headers_rejected(self):
        for item in ({"trust_env": True}, {"follow_redirects": True}, {"proxy": "https://proxy"},
                     {"headers": {"Authorization": "SECRET"}}, {"fallback": "openai"},
                     {"fallback_provider": "ollama"}, {"verify": False}):
            with self.subTest(item=item), self.assertRaises(ValueError):
                profiles.validate_profile(self.local(**item))

    def test_plaintext_keys_and_secret_bearing_unknown_fields_rejected_without_echo(self):
        for field in ("api_key", "token", "password", "credentials", "access_token", "secret"):
            with self.subTest(field=field), self.assertRaises(ValueError) as error:
                profiles.validate_profile(self.local(**{field: "DO-NOT-ECHO"}))
            self.assertNotIn("DO-NOT-ECHO", str(error.exception))

    def test_env_reference_is_only_a_variable_name_not_a_value_or_expansion(self):
        result = profiles.validate_profile(self.local(api_key_env="LOCAL_MODEL_API_KEY"))
        self.assertEqual(result["api_key_env"], "LOCAL_MODEL_API_KEY")
        for ref in ("${TOKEN}", "$TOKEN", "TOKEN=SECRET", "../TOKEN", "A B", "1TOKEN", " TOKEN"):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                profiles.validate_profile(self.local(api_key_env=ref))

    def test_dpapi_reference_is_opaque_id_not_file_path_or_secret_payload(self):
        result = profiles.validate_profile(self.remote(api_key_dpapi="model-credentials.main"))
        self.assertEqual(result["api_key_dpapi"], "model-credentials.main")
        self.assertEqual(result["api_key_env"], "")
        for ref in ("../secrets", "C:\\secrets.bin", "/secrets.bin", ".", "..", "secret\nvalue"):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                profiles.validate_profile(self.local(api_key_dpapi=ref))
        with self.assertRaises(ValueError):
            profiles.validate_profile(self.local(api_key_env="TOKEN", api_key_dpapi="store"))

    def test_default_env_references_are_metadata_only(self):
        self.assertEqual(profiles.validate_profile(self.remote())["api_key_env"], "OPENAI_API_KEY")
        self.assertEqual(profiles.validate_profile(self.local())["api_key_env"], "")

    def test_state_label_cannot_lie_about_remote_paid_endpoint(self):
        with self.assertRaises(ValueError):
            profiles.validate_profile(self.remote(state_label=profiles.LOCAL_STATE))

    def test_version_and_schema_rejected_without_coercion(self):
        for value in (None, [], "text", 1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                profiles.validate_profile(value)
        for version in (0, 2, "1", True, None):
            with self.subTest(version=version), self.assertRaises(ValueError):
                profiles.validate_profile(self.local(version=version))
        with self.assertRaises(ValueError):
            profiles.validate_profile(self.local(preset="unknown"))

    def test_numeric_bounds_are_finite_and_strict(self):
        bounds = {"max_tokens": (1, 131072), "num_gpu": (0, 999), "num_ctx": (2048, 131072),
                  "num_thread": (1, 128), "temperature": (0, 2), "top_p": (0, 1), "timeout": (1, 600)}
        for field, (low, high) in bounds.items():
            for good in (low, high):
                profiles.validate_profile(self.local(**{field: good}))
            for bad in (low - 1, high + 1, True, "1", None, math.nan, math.inf):
                with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                    profiles.validate_profile(self.local(**{field: bad}))
        with self.assertRaises(ValueError):
            profiles.validate_profile(self.local(max_tokens=1.0))

    def test_keep_alive_is_bounded_duration(self):
        for good in ("0", "-1", "2m", "24h", "30s"):
            profiles.validate_profile(self.local(keep_alive=good))
        for bad in ("forever", "9999999h", "2 minutes", 2, "-2m", "0h"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                profiles.validate_profile(self.local(keep_alive=bad))


class ProfilePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.path = self.directory / "explicit-test-profile.json"
        self.profile = {"preset": "ollama", "model": "test-selected", "api_key_env": "TEST_MODEL_KEY"}

    def test_roundtrip_only_nonsecret_settings(self):
        profiles.save_profile(self.path, self.profile)
        result = profiles.load_profile(self.path)
        self.assertEqual(result, profiles.validate_profile(self.profile))
        self.assertNotIn("api_key", json.loads(self.path.read_text(encoding="utf-8")))
        self.assertEqual(result["api_key_env"], "TEST_MODEL_KEY")
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_caller_secret_never_written_or_resolved(self):
        with patch.dict("os.environ", {"TEST_MODEL_KEY": "SECRET-NOT-FOR-DISK"}):
            profiles.save_profile(self.path, self.profile)
            loaded = profiles.load_profile(self.path)
            _, config = profiles.build_llm_config(loaded)
        self.assertEqual(config["api_key"], "")
        self.assertNotIn("SECRET-NOT-FOR-DISK", self.path.read_text(encoding="utf-8"))

    def test_plaintext_secret_rejected_before_any_file_change(self):
        self.path.write_text("ORIGINAL", encoding="utf-8")
        with self.assertRaises(ValueError):
            profiles.save_profile(self.path, {**self.profile, "api_key": "SECRET"})
        self.assertEqual(self.path.read_text(encoding="utf-8"), "ORIGINAL")
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_failed_replace_preserves_existing_and_cleans_temporary(self):
        self.path.write_text("ORIGINAL", encoding="utf-8")
        with patch("model_profiles.os.replace", side_effect=OSError("test replacement failure")):
            with self.assertRaises(OSError):
                profiles.save_profile(self.path, self.profile)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "ORIGINAL")
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_invalid_json_schema_duplicate_keys_and_nonfinite_rejected(self):
        for content in ("not-json", "[]", '{"model":"a","model":"b"}',
                        '{"model":"a","api_key":"SECRET"}',
                        '{"model":"a","timeout":NaN}', '{"model":"a","allow_cloud":1}'):
            self.path.write_text(content, encoding="utf-8")
            with self.subTest(content=content), self.assertRaises(ValueError):
                profiles.load_profile(self.path)

    def test_invalid_utf8_and_oversized_json_rejected(self):
        self.path.write_bytes(b"\xff\xfe")
        with self.assertRaises(ValueError):
            profiles.load_profile(self.path)
        self.path.write_bytes(b" " * (profiles.MAX_PROFILE_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "too large"):
            profiles.load_profile(self.path)

    def test_missing_file_and_parent_do_not_create_or_fallback(self):
        with self.assertRaises(FileNotFoundError):
            profiles.load_profile(self.path)
        with self.assertRaises(FileNotFoundError):
            profiles.save_profile(self.directory / "not-created" / "profile.json", self.profile)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_symlink_profile_rejected_without_following(self):
        # Boundary tested without requiring Windows symlink privileges.
        with patch("model_profiles.Path.is_symlink", return_value=True):
            with self.assertRaises(ValueError):
                profiles.save_profile(self.path, self.profile)
            with self.assertRaises(ValueError):
                profiles.load_profile(self.path)
        self.assertFalse(self.path.exists())


class BuildConfigTests(unittest.TestCase):
    def test_native_maps_only_supported_ollama_config_fields(self):
        provider_id, config = profiles.build_llm_config({"model": "selected"}, api_key="LOCAL-SECRET")
        self.assertEqual(provider_id, "llm:ollama")
        self.assertEqual(set(config), {"base_url", "model", "api_key", "native_api", "keep_alive",
                                      "num_gpu", "num_ctx", "num_thread", "max_tokens", "temperature",
                                      "top_p", "timeout"})
        self.assertTrue(config["native_api"])
        self.assertEqual(config["api_key"], "LOCAL-SECRET")

    def test_all_compatibility_presets_map_same_safe_registry_contract(self):
        for name, preset in profiles.provider_presets().items():
            if name == "ollama":
                continue
            profile = {"preset": name, "model": "human-selected", "allow_cloud": preset["cloud"]}
            provider_id, config = profiles.build_llm_config(profile, api_key="EXPLICIT-KEY" if preset["cloud"] else "")
            with self.subTest(name=name):
                self.assertEqual(provider_id, "llm:openai-compatible")
                self.assertEqual(set(config), {"base_url", "model", "api_key", "native_api",
                    "allow_cloud", "trust_env", "follow_redirects", "max_tokens", "temperature", "top_p", "timeout"})
                self.assertFalse(config["native_api"])
                self.assertFalse(config["trust_env"])
                self.assertFalse(config["follow_redirects"])
                self.assertNotIn("options", config)
                self.assertNotIn("num_ctx", config)
                self.assertNotIn("api_key_env", config)
                self.assertEqual(config["model"], "human-selected")

    def test_cloud_missing_secret_fails_even_if_env_ref_or_dpapi_ref_exists(self):
        for ref in ({"api_key_env": "OPENAI_API_KEY"}, {"api_key_dpapi": "separate-store"}):
            with patch.dict("os.environ", {"OPENAI_API_KEY": "UNAUTHORIZED-SECRET"}):
                with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "explicitly supplied"):
                    profiles.build_llm_config({"preset": "openai", "model": "selected", "allow_cloud": True, **ref})

    def test_cloud_opt_in_rechecked_even_when_key_supplied(self):
        with self.assertRaisesRegex(ValueError, "explicit human"):
            profiles.build_llm_config({"preset": "groq", "model": "selected"}, api_key="SECRET")

    def test_build_validates_key_without_echo_or_profile_mutation(self):
        data = {"model": "selected"}
        original = copy.deepcopy(data)
        for key in (" SECRET", "SECRET\r\nInjected: header", None, 123, "x" * 8193):
            with self.subTest(key_type=type(key)), self.assertRaises(ValueError) as error:
                profiles.build_llm_config(data, api_key=key)
            self.assertNotIn("SECRET", str(error.exception))
        self.assertEqual(data, original)

    def test_no_network_model_discovery_environment_read_or_credential_access(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError("DNS forbidden")), patch(
                "socket.socket", side_effect=AssertionError("network forbidden")), patch(
                "os.getenv", side_effect=AssertionError("environment access forbidden")), patch(
                "pathlib.Path.open", side_effect=AssertionError("implicit file access forbidden")):
            profiles.provider_presets()
            profiles.validate_profile({"preset": "vllm", "model": "selected"})
            provider_id, config = profiles.build_llm_config({"preset": "openai", "model": "selected",
                "allow_cloud": True, "api_key_dpapi": "separate-store"}, api_key="EXPLICIT-SECRET")
        self.assertEqual(provider_id, "llm:openai-compatible")
        self.assertEqual(config["api_key"], "EXPLICIT-SECRET")


if __name__ == "__main__":
    unittest.main()

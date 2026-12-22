"""Stage-B Symptom #7 FT — CUDA torch ENOSPC -> D: drive fallback.

Guards the commit b0e5020 path (install_gpu_torch in
tts/package_installer.py). If the primary C: install hits ENOSPC
the installer MUST retarget D:\\.nunba\\site-packages\\ instead of
failing the whole GPU setup.

Simulates:
- First _run_pip call: returns (False, '... No space left on device ...')
- Second _run_pip call (D: retry): returns (True, 'installed')
- Asserts the retry was issued with --target D:\\.nunba\\site-packages

Also guards:
- Non-ENOSPC failures do NOT trigger the D: retry (preserves error
  semantics — wrong-proxy / 403 / checksum should bubble up, not
  get mistaken for disk pressure).
- Success on first try skips the retry entirely.

Runs cross-platform by mocking: no real D: drive needed; no pip
subprocess spawned; no GPU detection needed (_run_pip is the only
surface touched).
"""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

_CU124_WHEEL = ("https://download-r2.pytorch.org/whl/cu124/"
                "torch-2.6.0%2Bcu124-cp312-cp312-win_amd64.whl")


class CudaTorchDDriveFallbackTests(unittest.TestCase):
    def _install_with_runs(self, run_pip_side_effect, gpu='nvidia', private=True):
        """Run install_gpu_torch under the given _run_pip side effects.

        Returns the list of _run_pip call args (one per call) for
        assertions about retry behavior.
        """
        from tts import package_installer as pi

        calls = []
        self.run_pip_kwargs = []

        # _run_pip's real signature.  This fake took only `timeout`, so since
        # 79dcd068 added stall_timeout every test here raised TypeError, and
        # the raise left install_gpu_torch's lock held, hanging the next test.
        def fake_run_pip(args, progress_cb=None, timeout=900,
                         stall_timeout=120, heartbeat_s=20):
            self.run_pip_kwargs.append({'timeout': timeout,
                                        'stall_timeout': stall_timeout})
            calls.append(list(args))
            nonlocal run_pip_side_effect
            if callable(run_pip_side_effect):
                return run_pip_side_effect(args)
            if isinstance(run_pip_side_effect, list):
                return run_pip_side_effect.pop(0)
            return run_pip_side_effect

        with patch.object(pi, "_run_pip", side_effect=fake_run_pip) as m:
            with patch.object(pi, "get_torch_variant", return_value="cpu"):
                with patch.object(pi, "get_user_site_packages",
                                  return_value="C:\\Users\\test\\.nunba\\site-packages"):
                    with patch.object(pi, "has_nvidia_gpu", return_value=(gpu == "nvidia")):
                        # Mock get_embed_site_packages so the stub-cleanup block
                        # doesn't error when torch/ doesn't exist.
                        with patch.object(pi, "get_embed_site_packages", return_value=None):
                            # The GPU reading at the top of install_gpu_torch
                            # is _gpu_kind's call to the vram_manager
                            # singleton's detect_gpu, so that is what is
                            # patched.  The module-level detect_gpu is only a
                            # wrapper around it: patched instead, a runner
                            # with no GPU answered "No GPU detected" (CI run
                            # 47710153497).
                            with patch("integrations.service_tools.vram_manager"
                                       ".vram_manager.detect_gpu",
                                       return_value={"name": "NVIDIA RTX 4080",
                                                     "cuda_available": True}):
                                # The build comes from the shared choice
                                # (gpu_torch_builds) for the bundled torch
                                # version; both are given here, so no index
                                # is read.  _activate_installed_torch is
                                # left out: the pip here is fake, so there
                                # is no new torch to make live, and running
                                # it re-imports this process's real torch.
                                with patch("os.makedirs"), \
                                        patch.object(pi, "_activate_installed_torch"), \
                                        patch.object(pi, "_make_private_d_drive_site",
                                                     return_value=private), \
                                        patch.object(pi, "_bundled_torch_version",
                                                     return_value="2.6.0", create=True), \
                                        patch.object(pi, "gpu_torch_builds", create=True,
                                                     return_value=[("cu124", _CU124_WHEEL)]):
                                    ok, msg = pi.install_gpu_torch()
            return calls, ok, msg

    def test_enospc_on_c_retries_to_d_drive(self):
        """Primary ENOSPC -> D: retry with --target flag."""
        side = [
            (False, "ERROR: Could not install packages... No space left on device"),
            (True,  "Successfully installed torch-2.4.0+cu124"),
        ]
        calls, ok, msg = self._install_with_runs(side)

        self.assertTrue(ok, f"Expected success after D: retry, got {msg}")
        self.assertEqual(len(calls), 2, f"Expected 2 pip calls, got {len(calls)}")

        # Second call MUST include --target pointing at D:\
        second = calls[1]
        self.assertIn("--target", second)
        target_arg = second[second.index("--target") + 1]
        self.assertTrue(
            target_arg.startswith("D:"),
            f"D: retry target must be on D: drive, got {target_arg!r}",
        )
        self.assertIn(".nunba", target_arg)

    def test_non_enospc_failure_does_not_retry_d(self):
        """A non-ENOSPC failure (403, 404, proxy) must NOT retry on D:.
        Otherwise you silently mask real pip errors as disk pressure."""
        side = [
            (False, "ERROR: Could not find a version that satisfies the requirement torch"),
        ]
        calls, ok, msg = self._install_with_runs(side)

        self.assertFalse(ok)
        self.assertEqual(
            len(calls), 1,
            "Non-ENOSPC failure must NOT trigger D: retry"
        )

    def test_success_on_first_try_skips_retry(self):
        """Happy path: one _run_pip call, success, no D: retry."""
        side = [
            (True, "Successfully installed torch-2.4.0+cu124"),
        ]
        calls, ok, msg = self._install_with_runs(side)

        self.assertTrue(ok)
        self.assertEqual(
            len(calls), 1,
            "Happy path must NOT issue a second pip call"
        )

    def test_d_retry_uses_no_deps_to_avoid_sub_enospc(self):
        """The D: retry must pass --no-deps because the dep tree (nvidia-
        cublas, cudnn, etc.) might also ENOSPC — spec keeps the retry
        narrow so the operator can install deps separately."""
        side = [
            (False, "No space left on device"),
            (True, "ok"),
        ]
        calls, ok, msg = self._install_with_runs(side)

        self.assertTrue(ok)
        self.assertIn("--no-deps", calls[1])

    def test_the_d_retry_keeps_the_long_stall_budget(self):
        """pip is silent for the whole 2.5 GB transfer (79dcd068): the D:
        retry needs the same stall budget as the first attempt."""
        side = [(False, "No space left on device"), (True, "ok")]
        self._install_with_runs(side)
        self.assertEqual([k['stall_timeout'] for k in self.run_pip_kwargs],
                         [1800, 1800])


    def test_a_d_drive_site_that_cannot_be_made_private_is_not_used(self):
        """Review of efab9501 (SECURITY): at a drive root every authenticated
        user can write into a folder, and workers load from this one.  If it
        cannot be made private to this user, C: full is a failure, not a
        retry on D:."""
        side = [
            (False, "ERROR: ... No space left on device"),
            (True, "ok"),
        ]
        calls, ok, msg = self._install_with_runs(side, private=False)

        self.assertFalse(ok)
        self.assertEqual(len(calls), 1, "no install into a shared D: folder")

    def test_a_faked_install_leaves_this_processs_torch_and_path_alone(self):
        """The fake pip here reports success, and install_gpu_torch then made
        the "installed" torch live in this process: it put the faked user
        site on sys.path, deleted every torch module from sys.modules and
        imported torch again.  On macOS CI a real torch sits in
        ~/.nunba/site-packages, so that import ran torch's __init__ a second
        time over the torch._C already loaded ("function '_has_torch_function'
        already has a docstring"); the error was swallowed and torch._C was
        left without torch, so every later `import torch` in the run failed
        the same way: the 19 setup errors in test_gpu_path_synthetic (probe
        run 49735074927)."""
        def torch_modules():
            return {k: v for k, v in sys.modules.items()
                    if k == 'torch' or k.startswith('torch.')}

        torch_before, path_before = torch_modules(), list(sys.path)
        _calls, ok, _msg = self._install_with_runs(
            [(True, "Successfully installed torch-2.4.0+cu124")])

        self.assertTrue(ok)
        self.assertEqual(sys.path, path_before)
        self.assertEqual(torch_modules(), torch_before)

if __name__ == "__main__":
    unittest.main()

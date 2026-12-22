"""Build the pinned public Community Forensics checkpoint into an offline ONNX model.

Run with an isolated build environment; see requirements-detector-build.txt.
Only public model files are downloaded. No document is uploaded or inspected.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
import urllib.request

MODEL = "OwensLab/commfor-model-384"
REVISION = "6076002bf0d9dd37537f965ee2f06f826c333b61"
WEIGHTS_SHA256 = "b89f36275f3bf5e2b040eee36597a8f19db051bff9a473a9cf7b2466284fb387"
PREPROCESS = "commfor-resize440-center384-imagenet-v1"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "runtime/models/community_forensics.onnx")
    args = parser.parse_args()
    import numpy as np
    import onnx
    import onnxruntime as ort
    import timm
    import torch
    from safetensors.torch import load_file

    torch.set_num_threads(2)
    torch.manual_seed(0)
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="rehat-detector-build-") as tmp:
        weights = Path(tmp) / "model.safetensors"
        url = f"https://huggingface.co/{MODEL}/resolve/{REVISION}/model.safetensors"
        digest = hashlib.sha256()
        print("Mengunduh checkpoint publik dengan revisi tetap...", flush=True)
        with urllib.request.urlopen(url, timeout=60) as response, weights.open("wb") as target:
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                target.write(chunk)
        if digest.hexdigest() != WEIGHTS_SHA256:
            raise SystemExit("Checksum checkpoint tidak sesuai; model tidak dipasang.")

        class Classifier(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.vit = timm.create_model("vit_small_patch16_384.augreg_in21k_ft_in1k", pretrained=False, num_classes=1)

            def forward(self, pixels):
                return self.vit(pixels)

        model = Classifier().eval()
        model.load_state_dict(load_file(str(weights)), strict=True)
        # Disable fused attention for portable ONNX export.
        for block in model.vit.blocks:
            block.attn.fused_attn = False
        sample = torch.randn(1, 3, 384, 384)
        temporary = output.with_suffix(".pending.onnx")
        try:
            torch.onnx.export(model, sample, str(temporary), input_names=["pixel_values"],
                              output_names=["logits"], opset_version=17, do_constant_folding=True)
            onnx.checker.check_model(str(temporary))
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            session = ort.InferenceSession(str(temporary), sess_options=options, providers=["CPUExecutionProvider"])
            with torch.inference_mode():
                reference = model(sample).numpy()
            converted = session.run(None, {"pixel_values": sample.numpy()})[0]
            error = float(np.abs(reference - converted).max())
            if not np.allclose(reference, converted, atol=1e-4, rtol=1e-4):
                raise SystemExit("Hasil ONNX berbeda dari checkpoint referensi; pemasangan dibatalkan.")
            model_hash = hashlib.sha256(temporary.read_bytes()).hexdigest()
            manifest = {"model": MODEL, "revision": REVISION, "checkpoint_sha256": WEIGHTS_SHA256,
                        "sha256": model_hash, "preprocess_version": PREPROCESS,
                        "license": "MIT", "opset": 17, "onnx_max_abs_error": error,
                        "threshold_calibrated_for_documents": False}
            temporary.chmod(0o600)
            os.replace(temporary, output)
            manifest_tmp = output.with_suffix(".pending.json")
            manifest_tmp.write_text(json.dumps(manifest, indent=2) + "\n")
            manifest_tmp.chmod(0o600)
            os.replace(manifest_tmp, output.with_suffix(".json"))
        finally:
            temporary.unlink(missing_ok=True)
        print(json.dumps({"installed": True, "model": MODEL, "revision": REVISION,
                          "bytes": output.stat().st_size, "onnx_max_abs_error": error}))


if __name__ == "__main__":
    main()

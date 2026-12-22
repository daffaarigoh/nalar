"""Private evaluation artifacts and provenance-aware dataset preparation."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PIL import Image, ImageOps

from .config import ROOT

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}


def private_destination(path: Path) -> Path:
    destination = path.resolve()
    if destination.is_relative_to(ROOT) and not any(destination.is_relative_to(ROOT / folder)
            for folder in ("Dataset", "runtime", ".runtime", "artifacts")):
        raise ValueError("Manifest dan laporan harus berada di penyimpanan privat, bukan source.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    return destination


def write_private(path: Path, data, *, jsonl=False):
    destination = private_destination(path)
    # Set permissions before writing content, not after exposing it temporarily.
    with destination.open("w", encoding="utf-8") as stream:
        destination.chmod(0o600)
        if jsonl:
            for row in data:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        else:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")


def difference_hash(path: Path) -> int:
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("L").resize((9, 8))
        pixels = image.tobytes()
    result = 0
    for y in range(8):
        for x in range(8):
            result = (result << 1) | (pixels[y * 9 + x] > pixels[y * 9 + x + 1])
    return result


def prepare_manifest(dataset: Path) -> tuple[list[dict], dict]:
    """The script-rendered origin is explicitly confirmed by the project owner.

    Scraping is a collection method, never a non-AI authenticity label. Patient,
    doctor, address, medical text and free-form annotations are never copied.
    Near duplicates are conservatively grouped; the grouping is not an edit or
    authenticity detector and can merge visually similar templates.
    """
    dataset = dataset.resolve()
    metadata = dataset / "annotations/metadata.jsonl"
    annotations = {}
    if metadata.is_file():
        for line in metadata.read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                path = (dataset / row["image_path"]).resolve()
                if not path.is_relative_to(dataset):
                    raise ValueError("Annotation path outside dataset")
                annotations[path] = row
    origin_meta = {
        "script_rendered": {"ai_generated": False, "provenance_verified": True,
                            "provenance_basis": "owner_confirmed_python_render", "code_assisted_by_ai": True},
        "scraped_unverified": {"ai_generated": None, "provenance_verified": False,
                               "provenance_basis": "collection_method_only", "code_assisted_by_ai": False},
        "generative_ai": {"ai_generated": True, "provenance_verified": True,
                          "provenance_basis": "owner_confirmed_generative_ai", "code_assisted_by_ai": False},
    }
    records, hashes = [], []
    for folder, origin in (("images", "script_rendered"), ("images1", "scraped_unverified"), ("generate_ai", "generative_ai")):
        folder_path = dataset / folder
        if not folder_path.exists():
            continue
        for path in sorted(folder_path.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
                continue
            if not path.resolve().is_relative_to(dataset):
                raise ValueError("Image path outside dataset")
            annotation = annotations.get(path.resolve(), {})
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            record = {"image_path": str(path.relative_to(dataset)), "sample_id": digest[:20], "sha256": digest,
                      "image_origin": origin, **origin_meta[origin],
                      "expected_pass": annotation.get("label") == "valid" if annotation.get("label") in {"valid", "invalid"} else None,
                      "template_group": annotation.get("template_type") if origin == "script_rendered" else None}
            records.append(record)
            hashes.append(difference_hash(path))
    parents = list(range(len(records)))

    def root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(a, b):
        parents[root(b)] = root(a)

    template_index = {}
    exact_pairs = near_pairs = 0
    for index, record in enumerate(records):
        group = record.get("template_group")
        if group:
            if group in template_index:
                union(index, template_index[group])
            template_index[group] = index
        for previous in range(index):
            exact = record["sha256"] == records[previous]["sha256"]
            near = (hashes[index] ^ hashes[previous]).bit_count() <= 2
            if exact or near:
                union(index, previous)
                exact_pairs += exact
                near_pairs += near and not exact
    components = {}
    for index in range(len(records)):
        components.setdefault(root(index), []).append(index)
    for members in components.values():
        identities = sorted(records[index]["sha256"] for index in members)
        group = hashlib.sha256("|".join(identities).encode()).hexdigest()[:20]
        split = "test" if int(group[:8], 16) % 5 < 2 else "calibration"
        conflicting_origins = len({records[index]["image_origin"] for index in members}) > 1
        for index in members:
            records[index]["group_id"] = group
            records[index]["split"] = split if records[index]["ai_generated"] is not None else "unlabeled"
            records[index]["cross_origin_similar_group"] = conflicting_origins
    return records, {"documents": len(records), "script_rendered": sum(r["image_origin"] == "script_rendered" for r in records),
                     "scraped_unverified": sum(r["image_origin"] == "scraped_unverified" for r in records),
                     "verified_generative_ai": sum(r["image_origin"] == "generative_ai" for r in records),
                     "groups": len(components), "exact_duplicate_pairs": exact_pairs,
                     "near_duplicate_pairs": near_pairs, "near_duplicate_grouping": "conservative_dhash_distance_le_2",
                     "calibration_ready": False, "missing": ["Verified images directly generated or edited by image AI in calibration and independent test splits"]}

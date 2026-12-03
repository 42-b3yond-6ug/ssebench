import json
from pathlib import Path
from typing import Any

import pytest
import yaml

import third_party
from third_party import DataError, Dataset, check_license, load, load_dataset, parse_config, render

ROOT = Path(__file__).resolve().parents[2]


def plain(value: Any) -> Any:
    """What the subset parser yields for a value PyYAML loaded: strings, and None for empty ones."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int | float):
        return str(value)
    return value or None


# PyYAML is the oracle: the subset parser must read every style it accepts the way
# a real YAML loader does.
BLOCK_SCALARS = {
    "literal": "notes: |\n  one\n    two\n\n  three\n\n\nnext: x\n",
    "literal strip": "notes: |-\n  one\n  two\n\n\nnext: x\n",
    "folded": "notes: >\n  one\n  two\n\n  three\nnext: x\n",
    "folded strip": "notes: >-\n  Upstream's tests pin the fix's helper; test.diff checks the behaviour\n  instead.\n",
    "folded more-indented": "notes: >\n  one\n  two\n    code\n    more\n  three\n\n    code\n\n  four\n",
    "folded leading empty lines": "notes: >-\n\n\n  one\n  two\n",
    "header comment": "notes: >- # for reviewers\n  one\n  two\n",
    "hash inside literal": "notes: |\n  # not a comment\n  a: b\n",
    "comment after the scalar": "a:\n  notes: |\n      text\n    # a comment\n  b: x\n",
    "nested": "detect:\n  notes: |-\n    one\n    two\n  reference: r.yaml\nlanguage: go\n",
    "sequence item": "items:\n  - |\n    one\n    two\n  - >-\n    three\n    four\n  - plain\n",
    "last key": "language: go\nnotes: |\n  end",
    "literal whitespace-only line": "notes: |\n  one\n    \n  two\n    \n",
    "folded whitespace-only lines": "notes: >-\n  one\n   \n\n  two\n  three\n",
    "folded whitespace-only line clip": "notes: >\n  one\n    \n  two\n",
    "literal whitespace-only line at EOF": "notes: |\n  one\n    ",
    "folded whitespace-only line at EOF": "notes: >\n  one\n    ",
    "empty line at EOF": "notes: |\n  one\n ",
    "flow sequence": "kinds: [repair, exploit, detect]\nempty: []\ntrailing: [a, b,]\n",
}


@pytest.mark.parametrize("text", BLOCK_SCALARS.values(), ids=BLOCK_SCALARS.keys())
def test_subset_matches_yaml(text: str) -> None:
    assert parse_config(text, "t") == yaml.safe_load(text)


DOC_EXAMPLES = [
    block.split("```", 1)[0]
    for block in (ROOT / "docs" / "dataset" / "manifest.md").read_text().split("```yaml\n")[1:]
    if "trigger_commit:" in block.split("```", 1)[0] or "kinds:" in block.split("```", 1)[0]
]


@pytest.mark.parametrize("text", DOC_EXAMPLES)
def test_manifest_doc_examples_parse(text: str) -> None:
    assert parse_config(text, "manifest.md") == plain(yaml.safe_load(text))


def test_manifest_doc_examples_found() -> None:
    assert len(DOC_EXAMPLES) >= 2


@pytest.mark.parametrize(
    "path", sorted((ROOT / "datasets").glob("*/*/sse/config.yaml")), ids=lambda p: p.parent.parent.name
)
def test_task_configs_match_yaml(path: Path) -> None:
    text = path.read_text()
    assert parse_config(text, str(path)) == plain(yaml.safe_load(text))


@pytest.mark.parametrize("text", ["notes: |\nnext: x\n", "next: x\nnotes: >-"])
def test_empty_block_scalar_is_none(text: str) -> None:
    assert parse_config(text, "t") == {"notes": None, "next": "x"}


@pytest.mark.parametrize(
    "text",
    [
        "notes: |+\n  keep\n",
        "notes: >+\n  keep\n",
        "notes: |2\n    indented\n",
        "notes: | text\n",
        "notes: >-\n    deep\n  shallow\n",
        "kinds: [a, [b]]\n",
        "kinds: ['a, b']\n",
        "kinds: [a] # comment\n",
        "kinds: [a, , b]\n",
        "kinds: [a: b, detect]\n",
        "kinds: [a:, detect]\n",
        "kinds: [? a, detect]\n",
        "kinds: {a: b}\n",
    ],
)
def test_unsupported_values_are_rejected(text: str) -> None:
    with pytest.raises(DataError):
        parse_config(text, "t")


def upstream(license_: str, **extra: Any) -> dict[str, Any]:
    return {"name": "X", "license": license_, "license_files": ["LICENSE.md", "LICENSE-ENTERPRISE.md"], **extra}


# A fictional source-available project whose files fall under two sets of terms.
RELAY = upstream(
    "LicenseRef-Relay-Community AND LicenseRef-Relay-Enterprise",
    license_refs={"LicenseRef-Relay-Community": "LICENSE.md", "LicenseRef-Relay-Enterprise": "LICENSE-ENTERPRISE.md"},
    note="source-available.",
)


@pytest.mark.parametrize(
    "meta",
    [
        RELAY,
        upstream(
            "Apache-2.0 AND LicenseRef-Relay-Commercial",
            license_refs={"LicenseRef-Relay-Commercial": "LICENSE.md"},
            note="commercial parts.",
        ),
        upstream("(MIT OR LicenseRef-a.b-1) AND Apache-2.0", license_refs={"LicenseRef-a.b-1": "LICENSE.md"}, note="n"),
        upstream("MIT"),
    ],
)
def test_license_refs_accepted(meta: dict[str, Any]) -> None:
    assert check_license("u", meta) == []


@pytest.mark.parametrize(
    ("meta", "error"),
    [
        (upstream("LicenseRef-a_b", note="n"), "unknown SPDX id(s) ['LicenseRef-a_b']"),
        (upstream("LicenseRef-", note="n"), "unknown SPDX id(s) ['LicenseRef-']"),
        (upstream("DocumentRef-d:LicenseRef-a", note="n"), "unknown SPDX id(s)"),
        (upstream("LicenseRef-a", note="n"), "LicenseRef-a has no license_refs entry"),
        (upstream("MIT", license_refs={"LicenseRef-a": "LICENSE.md"}), "lists LicenseRef-a, which the license"),
        (upstream("LicenseRef-a", license_refs={"LicenseRef-a": "COPYING"}, note="n"), "'COPYING' of LicenseRef-a"),
        (upstream("LicenseRef-a", license_refs={"LicenseRef-a": "LICENSE.md"}), "needs a note"),
    ],
)
def test_license_ref_errors(meta: dict[str, Any], error: str) -> None:
    errors = check_license("u", meta)
    assert len(errors) == 1 and error in errors[0], errors


PIN = "1" * 40
FIX = "2" * 40
REPO = "https://github.com/example/relay"


def make_dataset(root: Path, meta: dict[str, Any]) -> Path:
    task = root / "node-relay-1"
    (task / "sse" / "pocs").mkdir(parents=True)
    _ = (task / "sse" / "pocs" / "poc.ts").write_text("")
    _ = (task / "Dockerfile").write_text(f"RUN git clone {REPO}.git /src && cd /src && git checkout {PIN}\n")
    _ = (task / "sse" / "config.yaml").write_text(
        f"language: typescript\npatch_commit: {FIX}\nfiles:\n  poc:\n    - pocs/poc.ts\nnotes: >-\n  Folded\n  notes.\n"
    )
    data = {
        "upstreams": {REPO: meta},
        "tasks": {
            "node-relay-1": {
                "upstream": REPO,
                "report": "https://example.com/report",
                "pocs": [{"files": ["sse/pocs/poc.ts"], "kind": "written"}],
                "license_checked_at": PIN,
            }
        },
    }
    _ = (root / "third_party.json").write_text(json.dumps(data))
    return root


def test_license_ref_rendering(tmp_path: Path) -> None:
    tasks, upstreams, errors = load(make_dataset(tmp_path, RELAY))
    assert errors == []
    text = render(tasks, upstreams, Dataset(name="t"))
    assert third_party.LICENSE_REF_INTRO.splitlines()[0] in text
    assert (
        "- Terms outside the SPDX License List:"
        f" `LicenseRef-Relay-Community` in [`LICENSE.md`]({REPO}/blob/{PIN}/LICENSE.md);"
        f" `LicenseRef-Relay-Enterprise` in [`LICENSE-ENTERPRISE.md`]({REPO}/blob/{PIN}/LICENSE-ENTERPRISE.md)"
    ) in text


def test_spdx_only_dataset_has_no_license_ref_text(tmp_path: Path) -> None:
    tasks, upstreams, errors = load(make_dataset(tmp_path, upstream("MIT")))
    assert errors == []
    text = render(tasks, upstreams, Dataset(name="t"))
    assert "LicenseRef" not in text
    assert "Terms outside the SPDX License List" not in text


def test_pilot_declares_its_license() -> None:
    pilot = load_dataset(ROOT / "datasets" / "pilot")
    assert pilot == Dataset(name="pilot", license="CC-BY-4.0", license_file=True, security="../../SECURITY.md")


def test_a_dataset_without_a_license_has_no_license_section(tmp_path: Path) -> None:
    root = make_dataset(tmp_path / "relay-xd", upstream("MIT"))
    _ = (root / "dataset.yaml").write_text("version: relay-v1\nname: relay\n")
    tasks, upstreams, errors = load(root)
    assert errors == []
    text = render(tasks, upstreams, load_dataset(root))
    assert text.startswith("# Third-party material in the relay dataset\n")
    assert "for each of the 1 tasks in the relay dataset of SSEBench" in text
    assert "## How the dataset is licensed" not in text
    assert "CC BY" not in text and "pilot" not in text
    assert "Licenses are SPDX expressions" in text
    # Outside the repository, SECURITY.md is linked where it is published.
    assert f"[SECURITY.md]({third_party.SECURITY_URL})" in text


def test_a_declared_license_names_the_dataset_license(tmp_path: Path) -> None:
    root = make_dataset(tmp_path / "other", upstream("MIT"))
    _ = (root / "dataset.yaml").write_text("version: other-v1\nlicense: MIT\n")
    tasks, upstreams, errors = load(root)
    assert errors == []
    text = render(tasks, upstreams, load_dataset(root))
    assert text.startswith("# Third-party material in the other dataset\n")
    # Without a LICENSE file in the dataset there is nothing to link.
    assert "- Material written for SSEBench is licensed under `MIT`: task" in text
    # Upstream diffs keep their own license, which may be the dataset's as well.
    assert "keep the license listed for the task.\n" in text
    _ = (root / "LICENSE").write_text("MIT License\n")
    assert "licensed under [`MIT`](LICENSE)" in render(tasks, upstreams, load_dataset(root))


def test_dataset_name_and_license_must_be_strings(tmp_path: Path) -> None:
    _ = (tmp_path / "dataset.yaml").write_text("version: v1\nlicense: [MIT]\n")
    with pytest.raises(DataError, match="license must be a string"):
        _ = load_dataset(tmp_path)


@pytest.mark.parametrize("null", sorted(third_party.YAML_NULLS))
def test_a_null_name_or_license_is_absent(tmp_path: Path, null: str) -> None:
    folder = tmp_path / "unnamed"
    folder.mkdir()
    _ = (folder / "dataset.yaml").write_text(f"version: v1\nname: {null}\nlicense: {null}\n")
    info = load_dataset(folder)
    assert (info.name, info.license) == ("unnamed", None)

import pytest

from check_images import added_lines, copies, releases

DIFF = """\
--- a/claims.go
+++ b/claims.go
@@ -1 +1,5 @@
-	aud, _ := m["aud"].(string)
+	aud, ok := m["aud"].(string)
+	if !ok {
+	case ClaimStrings: return any(aud)
+	return verifyAudience(aud, cmp, required)
+	return verifyAudience(aud, cmp, required) || fallback
"""
FIX = added_lines(DIFF)


def test_only_long_added_lines_count() -> None:
    assert {name: len(lines) for name, lines in FIX.items()} == {"claims.go": 4}


@pytest.mark.parametrize(
    ("in_tree", "found", "fails"),
    [
        (set[str](), FIX["claims.go"], True),
        # grep -o reports only the longer of the two lines that overlap.
        (set[str](), {line for line in FIX["claims.go"] if not line.endswith("required)")}, True),
        (set[str](), {'aud, ok := m["aud"].(string)'}, False),
        (FIX["claims.go"], FIX["claims.go"], False),
    ],
)
def test_a_copy_holds_lines_that_the_tree_lacks(in_tree: set[str], found: set[str], fails: bool) -> None:
    assert bool(copies(FIX, in_tree, {"/go/pkg/mod/a/claims.go": found})) is fails


@pytest.mark.parametrize(
    ("manifest", "line", "path", "release"),
    [
        ("go.mod", "module code.sajari.com/docconv", "/go/pkg/mod/code.sajari.com/docconv@v1.3.8/pdf.go", True),
        ("go.mod", "module github.com/a/jwt/v4", "/go/pkg/mod/github.com/a/jwt@v3.2.0+incompatible/a.go", True),
        ("go.mod", "module github.com/a/jwt", "/go/pkg/mod/cache/download/github.com/a/jwt/v4/@v/v4.0.0.zip", True),
        ("go.mod", "module github.com/A/jwt", "/go/pkg/mod/github.com/!a/jwt/v4@v4.0.0/a.go", True),
        ("go.mod", "module gopkg.in/yaml.v3", "/go/pkg/mod/gopkg.in/yaml.v2@v2.4.0/yaml.go", True),
        # A requirement of another module leaves only the go.mod file of the release.
        ("go.mod", "module github.com/a/jwt", "/go/pkg/mod/cache/download/github.com/a/jwt/@v/v3.0.0.mod", False),
        ("go.mod", "module github.com/a/jwt", "/go/pkg/mod/github.com/a/jwt-extra@v1.0.0/a.go", False),
        ("Cargo.toml", 'name = "http"', "/usr/local/cargo/registry/src/index-1/http-0.2.1/src/lib.rs", True),
        ("Cargo.toml", 'name = "http"', "/usr/local/cargo/registry/cache/index-1/http-body-0.4.0.crate", False),
        ("pyproject.toml", 'name = "My.Project"', "/venv/site-packages/my_project-1.2.dist-info/METADATA", True),
        ("package.json", '  "name": "@scope/lib",', "/opt/node_modules/@scope/lib/package.json", True),
        ("package.json", '  "name": "lib",', "/opt/node_modules/lib/node_modules/other/package.json", False),
    ],
)
def test_releases_of_the_project(manifest: str, line: str, path: str, release: bool) -> None:
    assert bool(releases([(f"/src/project/{manifest}", line)], [path])) is release


def test_an_installed_copy_of_the_tree_is_no_release() -> None:
    info = "/venv/site-packages/project-1.0.dist-info"
    assert not releases([("/src/pyproject.toml", 'name = "project"')], [f"{info}/METADATA", f"{info}/direct_url.json"])

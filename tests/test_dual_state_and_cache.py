"""Unit tests for Dual-State separation (WORKING_TREE vs COMMITTED_HISTORY) and Hot-Chunk Cache."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

from src.graph.dual_state import DualStateManager
from src.graph.hot_cache import HotChunkCache
from src.indexer.git_indexer import VersionRAGIndexer


import subprocess


def _create_fallback_git_repo(repo_dir: Path) -> None:
    """Create a self-contained multi-commit Python git repo when data/repos/click is absent."""
    pkg = repo_dir / "src" / "click"
    pkg.mkdir(parents=True, exist_ok=True)
    utils_py = pkg / "utils.py"
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@chronographrag.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "ChronoTest"], cwd=repo_dir, check=True)

    utils_py.write_text(
        "def echo(message: str | None = None, nl: bool = True) -> None:\n"
        "    if message is not None:\n"
        "        print(message)\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial echo"], cwd=repo_dir, check=True, capture_output=True)

    utils_py.write_text(
        "def echo(message: str | None = None, file=None, nl: bool = True, err: bool = False) -> None:\n"
        "    if message is not None:\n"
        "        print(message)\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "add file and err params to echo"], cwd=repo_dir, check=True, capture_output=True)


def test_dual_state_and_cache() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="chrono_test_"))
    try:
        repo_dir = tmp / "click_clone"
        click_src = Path("data/repos/click")
        if click_src.exists():
            shutil.copytree(click_src, repo_dir)
        else:
            _create_fallback_git_repo(repo_dir)
        idx_dir = tmp / "idx"
        indexer = VersionRAGIndexer(index_dir=idx_dir)
        indexer.index_repo("click_test", repo_dir, commit_limit=20)
        indexer.build_vectors_and_bm25()

        dual = DualStateManager(indexer.db_path)
        clean_state = dual.refresh("click_test")
        assert clean_state["dirty_files"]["click_test"] == [], f"Expected clean repo, got {clean_state}"

        # Make an uncommitted working-tree edit to a Python file
        target_py = repo_dir / "src" / "click" / "utils.py"
        original = target_py.read_text(encoding="utf-8")
        target_py.write_text(
            original + "\n\ndef chrono_working_tree_probe(x: int) -> int:\n    return x * 42\n",
            encoding="utf-8",
        )

        dirty_state = dual.refresh("click_test")
        assert "src/click/utils.py" in dirty_state["dirty_files"]["click_test"]
        working_hits = dual.search_working("chrono_working_tree_probe", repo_filter="click_test")
        assert any(h["symbol_name"] == "chrono_working_tree_probe" for h in working_hits)

        # Verify COMMITTED_HISTORY lineage was NOT polluted by working-tree edit
        with sqlite3.connect(indexer.db_path) as conn:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM lineage WHERE symbol_name = 'chrono_working_tree_probe'"
            ).fetchone()[0]
        assert cnt == 0, "COMMITTED_HISTORY lineage must remain immutable!"

        diff_txt = dual.get_working_diff("click_test", "src/click/utils.py")
        assert "chrono_working_tree_probe" in diff_txt

        # Verify HotChunkCache hits, frequency persistence, and token savings telemetry
        cache = HotChunkCache(indexer.db_path)
        sample_hash = working_hits[0]["content_hash"]
        assert cache.get_chunk(sample_hash) is None
        cache.put_chunk(sample_hash, working_hits[0])
        assert cache.get_chunk(sample_hash) is not None
        cache.record_token_savings(served_tokens=400, full_file_equiv_tokens=4000)
        st = cache.stats()
        assert st["chunk_hits"] == 1 and st["chunk_misses"] == 1
        assert st["token_savings_pct"] == 90.0

        # Restore file & verify WORKING_TREE clears cleanly
        target_py.write_text(original, encoding="utf-8")
        cleaned = dual.refresh("click_test")
        assert cleaned["dirty_files"]["click_test"] == []
        assert dual.search_working("chrono_working_tree_probe", repo_filter="click_test") == []
        print("[PASS] Dual-State isolation, diff_working, and HotChunkCache verified!")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_dual_state_and_cache()

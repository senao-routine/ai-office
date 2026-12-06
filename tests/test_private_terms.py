# -*- coding: utf-8 -*-
"""公開物の門（R144-M3-S0a・正本= docs/session-identity.md の「公開物の門」）。

  ① 公開リポに入るファイル（git の追跡物＋新しいファイル − .gitignore − tools/_publish_excludes.sh）に表の語が 0
  ② 表（tests/private_terms.sha256）はハッシュの行だけ（平文を置かない）・開発の木では表が在る
  ③ 合成の語で「当たれば赤」: 英数の語・. と _ の付いた名前・日本語の語（文の中）に当たり、語の部分（works ⊂ frameworks）には当たらない
  ④ 落ちたときの出力は件数と file:line だけ（語を出さない）・語を足す道具は平文をどこにも書かない
表の中身（本人の私的な語）は本人の OK の後に入れる。語の足し方= `python3 tools/private_terms.py add < 語の一覧`。
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "private_terms.py"
sys.path.insert(0, str(ROOT / "tools"))
import private_terms as pt  # noqa: E402

# 合成の語（実在の語ではない）。どの公開物にも出てこない綴りにしてある。
SYN_ASCII = "zzqprivterm"
SYN_NAMED = "zzqprivterm_tool"
SYN_CJK = "架空語彙試験"
SYN_SHORT_PART = "zzqwork"          # 「zzqworkshop」の部分＝当たってはいけない


def _tmpdir():
    base = ROOT / "tests" / "artifacts" / ".tmp"
    base.mkdir(parents=True, exist_ok=True)
    return tempfile.mkdtemp(prefix="private-terms-", dir=base)


class PublicFilesTest(unittest.TestCase):
    def test_public_files_have_no_table_terms(self):
        if (ROOT / "tools" / "publish_snapshot.sh").exists():          # 開発の木（公開物では表を持たない形もありうる）
            self.assertTrue(pt.TABLE.exists(), "表が無い: tests/private_terms.sha256")
        table = pt.load_table()
        self.assertEqual(table.malformed, 0, "表に読めない行がある")
        hits = pt.scan(ROOT, table)
        self.assertEqual(hits, [], "公開物に表の語: " + pt.format_hits(hits))

    def test_table_holds_only_hashes(self):
        if not pt.TABLE.exists():
            self.skipTest("表が無い木")
        for number, raw in enumerate(pt.TABLE.read_text(encoding="utf-8").splitlines(), 1):
            line = raw.split("#", 1)[0].strip()
            if line:
                self.assertRegex(line, pt.LINE_RE, "tests/private_terms.sha256:%d はハッシュの行でない" % number)

    def test_public_file_set_follows_publish_excludes(self):
        files = set(pt.public_files(ROOT))
        must = {"server/source_procs.py", "tools/private_terms.py", "tests/test_private_terms.py"}
        must |= {p for p in ("docs/session-identity.md", "server/cli_attest.json") if (ROOT / p).exists()}
        live = ROOT / "tests" / "fixtures" / "live"
        must |= {str(p.relative_to(ROOT)) for p in live.iterdir()} if live.is_dir() else set()
        self.assertEqual(sorted(must - files), [])           # 公開物（フィクスチャ・文書・事実の台帳）は門の目に入る
        self.assertIn("CLAUDE.md", pt.publish_excludes(ROOT))
        for never in ("CLAUDE.md", "docs/ROADMAP.md", "verify.local"):
            self.assertNotIn(never, files)
        self.assertFalse([f for f in files if f.startswith((".claude/", "design/", "tests/artifacts/.tmp/", "logs/"))])


class SyntheticTermsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(_tmpdir())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "tools").mkdir()
        (self.tmp / "docs").mkdir()
        (self.tmp / "tools" / "a.py").write_text("x = 1\nrun ZZQPRIVTERM_tool.sh now\n", encoding="utf-8")
        (self.tmp / "docs" / "b.md").write_text("# 見出し\n\nこれは架空語彙試験です。\n", encoding="utf-8")
        (self.tmp / "tools" / "c.py").write_text("name = 'zzqworkshop'\n", encoding="utf-8")
        (self.tmp / "docs" / "d.md").write_text("確認は目視・zzqprivterm_tool.sh で行う\n", encoding="utf-8")
        self.files = ["tools/a.py", "docs/b.md", "tools/c.py"]

    def table_of(self, *terms):
        path = self.tmp / "t.sha256"
        path.write_text("".join(pt.entry(t) + "\n" for t in terms), encoding="utf-8")
        return pt.load_table(path)

    def test_each_kind_of_term_turns_red(self):
        for term, expect in ((SYN_ASCII, [("tools/a.py", 2)]), (SYN_NAMED, [("tools/a.py", 2)]),
                             (SYN_CJK, [("docs/b.md", 3)]), (SYN_SHORT_PART, [])):
            with self.subTest(kind=len(term)):
                self.assertEqual(pt.scan(self.tmp, self.table_of(term), self.files), expect)

    def test_name_glued_to_japanese_text_is_a_word(self):
        """「目視・a_b.sh」のように日本語の字（・ も含む）に続く英数の名前も語として当たる。"""
        for term in (SYN_ASCII, SYN_NAMED):
            with self.subTest(term_len=len(term)):
                self.assertEqual(pt.scan(self.tmp, self.table_of(term), ["docs/d.md"]), [("docs/d.md", 1)])

    def test_message_has_count_and_place_but_no_word(self):
        hits = pt.scan(self.tmp, self.table_of(SYN_ASCII, SYN_CJK), self.files)
        message = pt.format_hits(hits)
        self.assertIn("2 件", message)
        self.assertIn("tools/a.py:2", message)
        self.assertIn("docs/b.md:3", message)
        for word in (SYN_ASCII, SYN_CJK, SYN_NAMED):
            self.assertNotIn(word.lower(), message.lower())

    def test_empty_table_reads_nothing(self):
        self.assertEqual(pt.scan(self.tmp, self.table_of(), self.files), [])

    def test_cli_add_and_check_never_print_or_store_plaintext(self):
        table = self.tmp / "added.sha256"
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        add = subprocess.run([sys.executable, str(TOOL), "add", "--table", str(table)],
                             input="%s\n%s\n%s\n" % (SYN_ASCII, SYN_CJK, SYN_ASCII), capture_output=True,
                             text=True, encoding="utf-8", env=env, timeout=60)
        self.assertEqual(add.returncode, 0, add.stderr)
        stored = table.read_text(encoding="utf-8")
        rows = [line for line in stored.splitlines() if line and not line.startswith("#")]
        self.assertEqual(len(rows), 2)                       # 同じ語は 1 回だけ
        self.assertEqual(rows[1].split()[1], str(len(SYN_CJK)))   # 日本語の語は字数を添える
        # 語を足す道具が使った一時の木を照合する（check は語を出さず件数と file:line だけ）
        check = subprocess.run([sys.executable, str(TOOL), "check", "--table", str(table), "--root", str(self.tmp)],
                               capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
        self.assertEqual(check.returncode, 1)
        self.assertIn("件", check.stdout)
        for text in (stored, add.stdout, add.stderr, check.stdout, check.stderr):
            for word in (SYN_ASCII, SYN_CJK):
                self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()

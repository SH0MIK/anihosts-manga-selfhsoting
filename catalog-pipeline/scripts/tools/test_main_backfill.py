"""Regression tests for the two disjoint queues and the live verified snapshot."""
import sqlite3
import unittest
from unittest.mock import patch

from collect_missing import fetch_pages
from fill_main import main, read
from partial_sources import query, missing_query


class QueueTests(unittest.TestCase):
    def test_missing_is_disjoint_from_saved(self):
        db = sqlite3.connect(":memory:")
        db.executescript("""
        CREATE TABLE titles(manga_id,title,type,primary_banner,fallback_banner_count,
                            primary_poster,fallback_poster_count,saved_chapters);
        CREATE TABLE mappings(manga_id,mal_id,mangadex_id,anilist_id,kitsu_id);
        CREATE TABLE franchise_members(manga_id,is_official);
        CREATE TABLE chapters(manga_id,chapter_id,volume,chapter_number,pages,
                              language,source,image_count,has_images);
        INSERT INTO titles VALUES ('mal_1','unit','manga','wide',0,'tall',0,4);
        INSERT INTO mappings VALUES ('mal_1',1,'md',NULL,NULL);
        INSERT INTO chapters VALUES
            ('mal_1','saved','1','1',8,'en','mangadex',8,1),
            ('mal_1','missing','1','2',8,'en','mangadex',0,0),
            ('mal_1','inconsistent','1','3',8,'en','mangadex',3,1),
            ('mal_1','unknown',NULL,'4',8,'en','mangadex',0,0);
        """)
        self.assertEqual([r[6] for r in db.execute(query)], ["saved"])
        self.assertEqual([r[6] for r in db.execute(missing_query)], ["missing"])
        db.close()

    @patch("collect_missing.subprocess.check_output")
    def test_mismatch_before_request(self, request):
        row = dict(chapter_id="a"*36, mangadex_id="owner", volume="1",
                   chapter_number="2", language="en", pages=8)
        for key, value in (("volume","2"), ("chapter","3"), ("translatedLanguage","fr"),
                           ("pages",7), ("externalUrl","external")):
            attrs = dict(volume="1", chapter="2", translatedLanguage="en", pages=8)
            attrs[key] = value
            self.assertIsNone(fetch_pages(row, dict(id=row["chapter_id"], attributes=attrs,
                relationships=[dict(type="manga", id="owner")])))
        request.assert_not_called()


@unittest.skipUnless(main.is_file(), "No local Main snapshot")
class LiveSnapshotTests(unittest.TestCase):
    def test_consistent_volumes_pages_and_counts(self):
        db = read(main)
        try:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            for sql in (
                """SELECT 1 FROM titles t LEFT JOIN mappings m USING(manga_id)
                   WHERE m.mal_id IS NULL OR t.manga_id!='mal_'||m.mal_id OR
                    t.saved_chapters!=(SELECT count(*) FROM chapters WHERE manga_id=t.manga_id)
                    OR t.saved_image_urls!=(SELECT count(*) FROM chapter_images WHERE manga_id=t.manga_id)""",
                """SELECT 1 FROM chapters GROUP BY manga_id, CAST(volume AS INTEGER),
                      CAST(chapter_number AS REAL) HAVING count(*)>1""",
                """SELECT 1 FROM chapters c LEFT JOIN volumes v USING(manga_id,volume)
                   WHERE v.manga_id IS NULL OR c.pages<=0 OR c.image_count!=c.pages""",
                """SELECT 1 FROM chapters c LEFT JOIN chapter_images p USING
                    (manga_id,source,chapter_id,volume,chapter_number)
                    GROUP BY c.manga_id,c.source,c.chapter_id
                    HAVING count(p.image_url)!=c.pages OR count(DISTINCT p.page_no)!=c.pages
                        OR min(p.page_no)!=1 OR max(p.page_no)!=c.pages""",
                """SELECT 1 FROM chapter_images GROUP BY image_url HAVING count(*)>1""",
                """SELECT 1 FROM volumes v LEFT JOIN chapters c USING(manga_id,volume)
                    GROUP BY v.manga_id,v.volume HAVING v.chapter_count!=count(c.chapter_id)
                    OR v.pages_total!=sum(c.pages)""",
            ):
                self.assertIsNone(db.execute(sql + " LIMIT 1").fetchone(), sql)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()

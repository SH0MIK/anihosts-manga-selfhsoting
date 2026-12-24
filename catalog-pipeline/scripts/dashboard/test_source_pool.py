"""Exercise the in-memory cross-source joins without network access."""
import json
import threading
import unittest
from types import SimpleNamespace

import mega_collector as collector
from source_pool import Pool, effective


def row(site="atsu", mal=100, ani=200, title="Sample", poster=None, banner=None, **meta):
    return (site, site+"-series", title, mal, ani, poster, banner, json.dumps(meta))


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.engine = SimpleNamespace(rows={}, lock=threading.RLock())
        self.pool = Pool(self.engine)

    def put(self, r, chapters=None):
        k = r[:2]
        old = self.engine.rows.get(k, (None,))[0]
        self.engine.rows[k] = r, collector.Packed(chapters) if chapters else {}
        self.pool.observe(r, old)
        return r

    def test_every_provider_and_late_updates(self):
        primary = self.put(row(ani=None))
        self.assertFalse(self.pool.resolve(primary)["sources"])
        for site in collector.SITES[1:]:
            self.put(row(site, poster="https://example.org/p.png", status="Active", ids={"kitsu_id":"3"}))
        data = self.pool.resolve(primary)
        self.assertEqual({s["source"] for s in data["sources"]},set(collector.SITES)-{"atsu"})
        self.assertEqual(effective(primary,data)[4:6],(200,"https://example.org/p.png"))
        self.assertEqual(data["mappingIds"]["kitsu_id"],"3")
        self.assertEqual(data["filled"],{"status":"Active"})
        self.assertIsNone(primary[4])
        self.assertIsNone(primary[5])

    def test_name_only_and_different_edition(self):
        primary = self.put(row())
        self.put(row("fanfox",None,None))
        self.put(row("mangadex",title="Sample 2"))
        data = self.pool.resolve(primary,review=True)
        self.assertFalse(data["sources"])
        self.assertEqual(data["review"][0]["source"],"fanfox")

    def test_conflicting_crosswalk_held_and_repair(self):
        primary = self.put(row(ani=None))
        self.put(row("kitsu"))
        self.put(row("comick",ani=555))
        self.assertTrue(self.pool.resolve(primary)["blocked"])
        self.assertFalse(self.pool.resolve(primary)["sources"])
        self.put(row("comick",mal=9,ani=123))
        self.assertEqual(effective(primary,self.pool.resolve(primary))[4],200)
        self.assertFalse(self.pool.resolve(row("test",None,555))["sources"])

    def test_media_assets_and_export(self):
        primary = self.put(row())
        poster = "https://example.org/p"
        banner = "https://example.org/b"
        self.pool.artwork("mal_100",json.dumps([poster,poster,"https://x/p?token=123","http://x/p"]),
                          json.dumps([poster+"?size=xl",banner]))
        self.put(row("kitsu",origin="catalogue · mal_100",ids={"manga_id":"mal_100"}))
        m = self.pool.resolve(primary)
        self.assertEqual(m["posterUrls"],[poster])
        self.assertEqual(m["bannerUrls"],[banner])
        snap = list(self.engine.rows.values())
        exported = next(collector.tracker_export.rows(snap,collector.chapter_key,self.pool))
        self.assertEqual(exported[8:10], (poster,banner))
        self.assertEqual(exported[11][0]["staging_candidates"]["posterUrls"],[poster])
        self.assertNotIn("staging_candidates",next(collector.tracker_export.rows(snap,collector.chapter_key))[11][0])

    def test_identical_chapter_ids_are_separate(self):
        for s in ["atsu","mangadex"]:
            c = collector.chapter("same","1","1","en","",None,1,[(1,"https://example.org/"+s)])
            self.put(row(s),{"same":c})
        art = self.pool.resolve(row())
        self.assertEqual(art["sources"][0]["pages"],1)
        exported = next(collector.tracker_export.rows(list(self.engine.rows.values()),collector.chapter_key,self.pool))
        self.assertEqual(len(exported[-1]),2)
        for c in exported[-1]:
            self.assertEqual(c["images"][0]["url"],"https://example.org/"+c["source"])


if __name__ == "__main__":
    unittest.main()


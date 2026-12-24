import unittest
from verify_main import ordered

class OrderTests(unittest.TestCase):
    def setUp(self):
        self.title=dict(total_chapters=2,saved_chapters=2,total_volumes=2,saved_image_urls=2)
        self.pages=[dict(volume=str(i),chapter_number=str(i),source="test",chapter_id=str(i),page_no=1,image_url=str(i)) for i in [1,2]]
        self.chapters=[dict(p,pages=1,image_count=1,language="en",has_images=1) for p in self.pages]
        self.volumes=[dict(volume=str(i),chapter_count=1,pages_total=1) for i in [1,2]]

    def test_order(self):
        self.assertEqual(ordered(self.title,self.chapters,self.pages,self.volumes),["1","2"])

    def test_rejections(self):
        for row,k,v in [(self.title,"total_volumes",0),(self.title,"total_chapters",3),
                        (self.pages[0],"volume","2"),(self.pages[0],"page_no",2),
                        (self.pages[0],"image_url","2"),(self.pages[0],"chapter_id","2"),
                        (self.chapters[0],"language","fr"),(self.chapters[1],"chapter_number","3"),
                        (self.chapters[0],"pages",2),(self.volumes[0],"chapter_count",2)]:
            with self.subTest(field=k):
                old=row[k]
                row[k]=v
                with self.assertRaises(ValueError):
                    ordered(self.title,self.chapters,self.pages,self.volumes)
                row[k]=old

if __name__=="__main__": unittest.main()

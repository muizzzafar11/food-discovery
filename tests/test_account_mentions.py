import unittest
from food_discovery.preprocessing.account_mentions import mentions, recover_handles


class MentionTests(unittest.TestCase):
    def test_provider_names_and_ids(self):
        for label, username in (("The king shawarma","thekingshawarmaottawa"),("Mr Shawarma Ottawa","mrshawarmaottawa"),("Costco Wholesale","costco")):
            entry=dict(id=123,name=username,nickName=label)
            caption="Review of Bakery @"+label
            rows=mentions("tiktok",dict(description=caption,raw=dict(detailedMentions=[entry,entry])))
            self.assertEqual(len(rows),1)
            for value in ("@"+label,"@"+username,"123"):
                seller=dict(name="Bakery",business_handles=[value,"@invented"],price=12)
                issues=[]
                recover_handles(dict(sellers=[seller]),dict(description=caption,account_mentions=rows),{},issues)
                self.assertEqual(seller,dict(name="Bakery",business_handles=["@"+username],price=12))
                self.assertEqual(len(issues),1)

    def test_ambiguous_missing_and_prior(self):
        caption="Visit Bakery @Shared Name"
        entries=[dict(id=i,name=n,nickName="Shared Name") for i,n in enumerate(("one","two",None))]
        row=dict(description=caption,account_mentions=mentions("tiktok",dict(description=caption,raw=dict(detailedMentions=entries))))
        for name,prior in (("@madeup",{}),("Bakery",dict(sellers=[dict(name="Bakery",business_handles=["@one"])]))):
            with self.assertRaises(ValueError):
                recover_handles(dict(sellers=[dict(name=name,business_handles=["@Shared Name"])]),row,prior,[])

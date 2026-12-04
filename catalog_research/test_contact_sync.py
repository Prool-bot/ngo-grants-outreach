import unittest
import datetime as dt
from bs4 import BeautifulSoup
from catalog_research.contact_sync import extract, generic_email, phone, key, eligible_new, canonical_profile, balanced, classify_candidate, description_for, neutral_sentence, site_evidence, state_key, available_for_attempt, state_requests, collection_slot, select_balanced, directory_links

class ContactTests(unittest.TestCase):
    def test_organization_only(self):
        html='''<header><a href="tel:+380441234567">Call center</a></header>
        <a href="mailto:info@example.org">info</a>
        <a href="mailto:jane.doe@example.org">Jane Doe</a>
        <section><a href="tel:+380501234567">Jane Doe</a></section>
        <script type="application/ld+json">{"@type":"Organization","address":{"@type":"PostalAddress","addressLocality":"Kyiv"},"email":"office@example.org"}</script>'''
        emails, phones, cities=extract(BeautifulSoup(html,"html.parser"))
        self.assertEqual(set(emails),{"info@example.org","office@example.org"})
        self.assertEqual(phones,["+380441234567"])
        self.assertEqual(cities,["Київ"])
    def test_validation(self):
        self.assertEqual(phone("067-123-45-67"),"+380671234567")
        self.assertEqual(phone("123456789"),"")
        self.assertEqual(generic_email("mailto:info@example.org?subject=x"),"info@example.org")
        self.assertEqual(generic_email("person@example.org"),"")
        self.assertEqual(key("Example, Ltd."),key("Example Ltd"))

    def test_new_entry_requires_phone_and_email_not_city(self):
        self.assertTrue(eligible_new({"email":("info@example.org","url"),"phone":("+380441234567","url")}))
        self.assertFalse(eligible_new({"email":("info@example.org","url"),"city":("Київ","url")}))
        self.assertFalse(eligible_new({"phone":("+380441234567","url")}))
    def test_explicit_organization_phone(self):
        html='<p>Телефон: +38 (044) 123-45-67</p><p>Іван: +38 (050) 123-45-67</p>'
        soup=BeautifulSoup(html,"html.parser")
        self.assertEqual(extract(soup,contact_page=True)[1],["+380441234567"])
        self.assertEqual(extract(soup)[1],[])
    def test_category_and_balancing(self):
        self.assertEqual(canonical_profile("Фаховий коледж", "EDU-01 — Університети", {"Коледжі":"EDU-02"}),"Коледжі")
        self.assertEqual(canonical_profile("Example","unknown",{}),"")
        items=[(None,"a","X"),(None,"b","X"),(None,"c","Y")]
        self.assertEqual([i[2] for i in balanced(items,0)],["X","Y","X"])

    def test_animal_rehabilitation_not_human(self):
        cats=[{"code":"DEV-07","label":"Реабілітаційні центри","query":"реабілітаційний центр"}]
        result={"evidence":("Парк диких тварин; центр реабілітації тварин; реабілітаційний центр","https://example.org")}
        self.assertEqual(classify_candidate("Парк хижаків Арден","Реабілітаційні центри",result,cats),("","animal_not_human_rehabilitation"))
        result={"evidence":("Реабілітаційний центр, фізична терапія пацієнтів","https://example.org")}
        self.assertEqual(classify_candidate("Центр","Реабілітаційні центри",result,cats)[1],"confirmed")
    def test_portal_and_cultural_center_disambiguation(self):
        cats=[{"code":"FIN-09","label":"FinTech-компанії","query":"фінтех"},
              {"code":"MED-03","label":"Тематичні інформаційні портали","query":"інформаційний портал"},
              {"code":"NGO-11","label":"Ресурсні центри для ГО","query":"ресурсний центр громадських організацій"},
              {"code":"ART-07","label":"Культурні центри","query":"культурний центр"}]
        self.assertEqual(classify_candidate("Мінфін","FinTech-компанії",{"evidence":("Фінансовий портал про економіку","url")},cats),("Тематичні інформаційні портали","corrected"))
        self.assertEqual(classify_candidate("Шелтер","Ресурсні центри для ГО",{"evidence":("Культурно-громадський центр","url")},cats),("Культурні центри","corrected"))
        self.assertEqual(classify_candidate("Невідома компанія","FinTech-компанії",{"evidence":("Контакти і послуги","url")},cats),("","category_unconfirmed"))
    def test_neutral_description(self):
        self.assertEqual(neutral_sentence("Ласкаво просимо! Найкращий магазин художніх матеріалів."),"")
        self.assertEqual(neutral_sentence("Магазин художніх матеріалів &amp; товарів для творчості 🎨."),"Магазин художніх матеріалів & товарів для творчості.")
        cat={"code":"ART-01","label":"Художні магазини","query":"художній магазин"}
        desc,url,method=description_for(cat["label"],{"description":("Контактна інформація.","url"),"evidence":("Художні матеріали","source")},cat)
        self.assertEqual(desc,"Магазин художніх матеріалів і товарів для творчості.")
        self.assertEqual(url,"source")
    def test_evidence_from_about(self):
        soup=BeautifulSoup('<title>Мистецький центр</title><main><p>Культурний центр проводить освітні та мистецькі заходи для молоді.</p></main>',"html.parser")
        evidence,desc=site_evidence(soup,about=True)
        self.assertIn("Культурний центр",evidence)
        self.assertTrue(desc.endswith("."))

    def test_retry_history(self):
        k=state_key("new","https://www.example.org/contact")
        self.assertEqual(k,state_key("new","https://example.org/about"))
        self.assertNotEqual(k,state_key("enrich","https://example.org"))
        h={k:[k,"2026-12-07","","missing_contact","2026-11-30","1"]}
        self.assertFalse(available_for_attempt(h,k,"2026-12-01"))
        self.assertTrue(available_for_attempt(h,k,"2026-12-07"))
    def test_underrepresented_category_first(self):
        items=[(None,"a","X"),(None,"b","Y"),(None,"c","Z")]
        self.assertEqual([x[2] for x in balanced(items,0,{"X":20,"Y":0,"Z":3})],["Y","Z","X"])
    def test_homepage_description_rejected(self):
        self.assertEqual(neutral_sentence("Головна сторінка Чернівецького національного університету імені Юрія Федьковича"),"")
    def test_history_writes_update_not_duplicate(self):
        props={"sheetId":8,"gridProperties":{"rowCount":3}}
        data=[["header"],["old","2026-12-01","","","",""]]
        changes={"old":["old","2026-12-07","","","",""],"new":["new","2026-12-07","","","",""]}
        requests=state_requests(props,data,{},changes)
        self.assertEqual([r["updateCells"]["start"]["rowIndex"] for r in requests],[1,2])

    def test_four_daily_slots(self):
        for hour,minute,expected in [(9,29,None),(9,30,0),(11,29,0),(11,30,1),(14,30,2),(16,30,3),(19,0,None)]:
            self.assertEqual(collection_slot(dt.datetime(2026,12,1,hour,minute)),expected)
        self.assertIsNone(collection_slot(dt.datetime(2026,12,5,10,0)))
    def test_sector_caps(self):
        labels={"Universities":"EDU-01","Colleges":"EDU-02","Charities":"NGO-03","Publishers":"ART-10"}
        items=[(None,str(i),p,"","https://example.org",[]) for p in labels for i in range(100)]
        result=select_balanced(items,250,labels,0,{"Universities":100})
        self.assertLessEqual(sum(x[2] in ("Universities","Colleges") for x in result),63)
        self.assertEqual(set(x[2] for x in result),set(labels))
        self.assertLessEqual(max(sum(x[2]==p for x in result) for p in labels),21)
    def test_public_directory_organization_links(self):
        soup=BeautifulSoup('<a href="https://example.org/">Благодійний фонд Надія</a><a href="https://facebook.com/name">Благодійний фонд Інший</a><a href="https://other.org/">Іван Іванов</a>',"html.parser")
        rows=directory_links(soup,"https://vboabu.org.ua/abumembers","charity",{"NGO-03":"Благодійні фонди"})
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][2],"Благодійні фонди")


class BroadSearchTests(unittest.TestCase):
    def test_general_lead_no_prior_classification(self):
        from catalog_research.contact_sync import general_lead,GENERAL_PROFILE
        item=general_lead("Веселка","https://example.org/","https://www.openstreetmap.org/node/123")
        self.assertEqual(item[2],GENERAL_PROFILE)
        self.assertEqual(item[3],"")
        self.assertIsNone(general_lead("Веселка","https://facebook.com/example","source"))
        self.assertIsNone(general_lead("Аграрна компанія","https://example.org","source"))

    def test_website_classification(self):
        from catalog_research.contact_sync import classify_general
        cats=[{"code":"ART-01","label":"Художні магазини","query":"художній магазин"},
              {"code":"NGO-03","label":"Благодійні фонди","query":"благодійний фонд"}]
        self.assertEqual(classify_general("Веселка",{"evidence":("Веселка — магазин художніх матеріалів","source")},cats),("Художні магазини","broad_confirmed"))
        self.assertEqual(classify_general("Веселка",{"evidence":("Веселка — продуктовий супермаркет","source")},cats)[1],"outside_classifier")
        self.assertEqual(classify_general("Веселка",{"evidence":("Інший благодійний фонд","source")},cats)[1],"broad_identity_unconfirmed")

    def test_budget_not_lost_to_sector_caps(self):
        from catalog_research.contact_sync import select_for_research,GENERAL_PROFILE
        labels={"Universities":"EDU-01"}
        items=[(None,str(i),"Universities","",f"https://site{i}.example",[]) for i in range(100)]
        items += [(None,"Broad"+str(i),GENERAL_PROFILE,"",f"https://broad{i}.example",[]) for i in range(20)]
        chosen=select_for_research(items,100,labels,0,{})
        self.assertEqual(len(chosen),100)
        self.assertEqual(sum(x[2]==GENERAL_PROFILE for x in chosen),20)
        self.assertEqual(len({x[4] for x in chosen}),100)

    def test_source_failure_isolated(self):
        from unittest.mock import patch
        import requests
        from catalog_research.contact_sync import broad_candidates,GENERAL_PROFILE
        item=(None,"Приклад",GENERAL_PROFILE,"","https://example.org",[""]*10)
        with patch("catalog_research.contact_sync.osm_leads",side_effect=requests.exceptions.Timeout), patch("catalog_research.contact_sync.wikidata_general_leads",return_value=[item]):
            self.assertEqual(broad_candidates(None,0),[item])


class IndependentDirectoryTests(unittest.TestCase):
    def test_only_public_member_detail_paths(self):
        from catalog_research.contact_sync import directory_profile_links
        soup=BeautifulSoup('<a href="/member/company/">One</a><a href="/members/page/2/">Page</a><a href="https://example.org/member/company/">Other</a>',"html.parser")
        self.assertEqual(directory_profile_links(soup,"https://eba.com.ua/members/","eba"),["https://eba.com.ua/member/company/"])

    def test_profile_uses_website_only(self):
        from catalog_research.contact_sync import profile_leads,GENERAL_PROFILE
        soup=BeautifulSoup('<h1>Example Company</h1><li>Сайт: <a href="https://example.org/">https://example.org/</a></li><a href="mailto:personal@example.org">Person</a><a href="https://linkedin.com/in/person">Person</a><a href="https://news.example.net/">News</a>',"html.parser")
        rows=profile_leads(soup,"https://eba.com.ua/member/example/")
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][2],GENERAL_PROFILE)
        self.assertEqual(rows[0][4],"https://example.org/")
        self.assertEqual(rows[0][3],"")

    def test_exhibition_ukrainian_sites_only(self):
        from catalog_research.contact_sync import direct_directory_leads
        soup=BeautifulSoup('<table><tr><td>Company A</td><td>A1</td><td>Україна</td><td>Brand</td><td><a href="https://example.ua/">site</a></td></tr><tr><td>Company B</td><td>A2</td><td>Китай</td><td>Brand</td><td><a href="https://example.cn/">site</a></td></tr></table>',"html.parser")
        rows=direct_directory_leads(soup,"https://kyivbuild.com.ua/visitors/exhib-list","exhibitors")
        self.assertEqual([r[0] for r in rows],[None])
        self.assertEqual([r[1] for r in rows],["Company A"])

    def test_partner_card_name(self):
        from catalog_research.contact_sync import direct_directory_leads
        soup=BeautifulSoup('<article><h3>Example Foundation</h3><a href="https://example.org/">Сайт партнера</a><a href="https://unrelated.org/">Документи</a></article>',"html.parser")
        rows=direct_directory_leads(soup,"https://kibit.edu.ua/partnery/","education")
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][1],"Example Foundation")

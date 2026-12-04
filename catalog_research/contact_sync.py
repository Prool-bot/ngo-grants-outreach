"""Enrich the private working Sheet with publicly listed organization-level contacts.
No email sending, personal-contact extraction, or contact artifacts.
"""
import argparse
import datetime as dt
import ipaddress
import hashlib
from zoneinfo import ZoneInfo
import html
import unicodedata
import json
import os
import re
import socket
import time
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit, unquote
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

SID = "1vILlO0NL4MUahv7zThKMIHud9mvWd0m8p5BWFyvLu28"
TITLE = "Контрагенти"
GENERAL_PROFILE = "Загальний пошук"
WORKING_SHEET_ID = 210000014
ARCHIVE_SHEET_ID = 833362894
STATE_TITLE = "Стан збору контактів"
STATE_HEADER = ["Ключ","Повторити після (ISO)","Категорія","Результат","Остання перевірка","ID прогону"]
HEADER = ["Назва організації","Профіль діяльності","Email","Телефон","Місто","Код категорії","Категорія","Короткий опис діяльності","Статус контакту","Сайт / офіційна сторінка"]
UA = "NGOGrantsCatalog/1.0 (+https://github.com/Prool-bot/ngo-grants-outreach)"
ROLES = re.compile(r"^(inbox|pressa|redakcia|redaktsiya|redakcija|reklam|info|office|contact[s]?|hello|sales|marketing|advert|advertising|ads|adv|reklama|pr|press|editor|editorial|support|order[s]?|admin|partnership[s]?|partner[s]?|communication[s]?|reception|secretariat|service|shop|general|mail|enquiries|inquiries|rektorat|rectorate|kanz|kanc|kanzeliaria|chancellery|admission[s]?|customer[._-]?service)(?:[._-](?:ua|ukraine|kyiv|lviv|kharkiv|odesa|dnipro|team))?$",re.I)
EMAIL = re.compile(r"[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9.-]+\.[A-Z]{2,}",re.I)
EXCLUDED = re.compile(r"аграр|сільськогосподар|agricultur|agronom|ветеринар|рослинництв|plant variety|природокористування|військов|military|\.mil\.gov\.ua",re.I)
CONTACT = re.compile(r"kontakty|kontakti|contacts?|reklama|advertis|контакт|реклам|зв[’'ʼ]?язок|contact|kontakt|співпрац|партнерств|collaboration|partnership",re.I)
SOCIAL = ("facebook.com","instagram.com","linkedin.com","t.me","youtube.com","twitter.com","x.com")
CITIES = ["Київ","Харків","Одеса","Львів","Дніпро","Запоріжжя","Вінниця","Полтава","Чернігів","Черкаси","Суми","Житомир","Рівне","Луцьк","Тернопіль","Івано-Франківськ","Ужгород","Хмельницький","Чернівці","Кропивницький","Миколаїв","Херсон","Кременчук","Кривий Ріг","Кам'янець-Подільський","Павлоград"]
CITY_MAP = dict(zip(["Kyiv","Kharkiv","Odesa","Lviv","Dnipro","Zaporizhzhia","Vinnytsia","Poltava","Chernihiv","Cherkasy","Sumy","Zhytomyr","Rivne","Lutsk","Ternopil","Ivano-Frankivsk","Uzhhorod","Khmelnytskyi","Chernivtsi","Kropyvnytskyi","Mykolaiv","Kherson","Kremenchuk","Kryvyi Rih","Kamianets-Podilskyi","Pavlohrad"], CITIES))

def key(v):
    return re.sub(r"[^\w]+","",str(v).casefold())
def email_key(v):
    return str(v).strip().casefold()
def host(u):
    return (urlsplit(u).hostname or "").lower().removeprefix("www.")
def safe_url(u):
    try:
        p=urlsplit(u)
        if p.scheme not in ("https","http") or p.username or p.password or p.port not in (None,80,443) or not p.hostname:
            return False
        h=host(u)
        if any(h==s or h.endswith("."+s) for s in SOCIAL):
            return False
        return all(ipaddress.ip_address(x[4][0]).is_global for x in socket.getaddrinfo(p.hostname,p.port or (443 if p.scheme=="https" else 80),type=socket.SOCK_STREAM))
    except (ValueError,OSError):
        return False

def fetch(session,url,base,robots=True,redirects=1):
    if not safe_url(url) or host(url)!=host(base):
        return None
    if robots:
        rp=RobotFileParser()
        root=urlsplit(url)
        rurl=f"{root.scheme}://{root.netloc}/robots.txt"
        cache=getattr(session,"_catalog_robots",{})
        session._catalog_robots=cache
        if rurl not in cache:
            rr=fetch(session,rurl,base,False)
            if rr is None or rr.status_code not in (200,404):
                cache[rurl]=False
            elif rr.status_code==404:
                cache[rurl]=True
            else:
                rp.parse(rr.text.splitlines())
                cache[rurl]=rp
        policy=cache[rurl]
        if policy is False or (policy is not True and not policy.can_fetch(UA,url)):
            return None
    try:
        response=session.get(url,timeout=(4,7),allow_redirects=False,stream=True)
        if response.is_redirect:
            target=urljoin(url,response.headers.get("Location",""))
            response.close()
            # Follow only same-host HTTP-to-HTTPS or www redirects; never leave official domain.
            if host(target)!=host(base) or target==url or not safe_url(target):
                return None
            if redirects:
                return fetch(session,target,base,robots,redirects-1)
            return None
        if response.status_code not in (200,404):
            response.close()
            return None
        buf=bytearray()
        for chunk in response.iter_content(65536):
            buf.extend(chunk)
            if len(buf)>1500000:
                response.close()
                return None
        response._content=bytes(buf)
        response.close()
        return response
    except requests.RequestException:
        return None

def phone(v):
    if not re.fullmatch(r"[+0-9\s().-]+",str(v)):
        return ""
    d=re.sub(r"\D","",str(v))
    if len(d)==10 and d.startswith("0"):
        d="38"+d
    return "+"+d if len(d)==12 and d.startswith("380") else ""

def generic_email(v,known=""):
    v=unquote(str(v)).removeprefix("mailto:").split("?")[0].strip()
    if not EMAIL.fullmatch(v):
        return ""
    if email_key(v)==email_key(known) or ROLES.fullmatch(v.split("@")[0]):
        return v
    return ""

def structured(soup):
    def visit(obj):
        if isinstance(obj,list):
            for i in obj:
                yield from visit(i)
        elif isinstance(obj,dict):
            typ=obj.get("@type",[])
            if isinstance(typ,str):
                typ=[typ]
            if any(t in ("Organization","LocalBusiness","Store","EducationalOrganization","CollegeOrUniversity","NGO","Corporation","Library","BookStore","Museum","NewsMediaOrganization") for t in typ):
                yield obj
            if "@graph" in obj:
                yield from visit(obj["@graph"])
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            yield from visit(json.loads(script.string or script.get_text()))
        except (ValueError,TypeError):
            continue

def extract(soup,known="",contact_page=False):
    emails,phones,cities=[],[],[]
    def add(seq,v):
        if v and v not in seq:
            seq.append(v)
    for obj in structured(soup):
        for v in [obj]+([obj["contactPoint"]] if isinstance(obj.get("contactPoint"),dict) else obj.get("contactPoint",[]) if isinstance(obj.get("contactPoint"),list) else []):
            if not isinstance(v,dict):
                continue
            add(emails,generic_email(v.get("email",""),known))
            add(phones,phone(v.get("telephone","")))
        addresses=obj.get("address",[])
        if isinstance(addresses,dict):
            addresses=[addresses]
        if isinstance(addresses,list):
            for a in addresses:
                if isinstance(a,dict):
                    c=str(a.get("addressLocality","")).strip()
                    if c and len(c)<80:
                        add(cities,CITY_MAP.get(c,c))
    # Only generic organizational mailboxes; office telephone links in site-wide header/footer.
    for a in soup.select("a[href^='mailto:']"):
        add(emails,generic_email(a["href"],known))
    for a in soup.select("header a[href^='tel:'], footer a[href^='tel:'], [role='banner'] a[href^='tel:'], [role='contentinfo'] a[href^='tel:']"):
        add(phones,phone(unquote(a["href"][4:])))
    # A number explicitly labelled as a general office or call-centre channel.
    for a in soup.select("a[href^='tel:']"):
        context=a.parent.get_text(" ",strip=True) if a.parent else ""
        if len(context)<160 and re.search(r"кол[- ]?центр|гаряч[аої] ліні|приймальн|телефон офіс|відділ продаж|call.cent[er]+|reception|office phone|general enquiries",context,re.I):
            add(phones,phone(unquote(a["href"][4:])))
    # Explicit organizational contact labels on official contact pages, not unlabeled personal numbers.
    if contact_page:
        # Public central office/department channels only.
        org_context=re.compile(r"редакці|відділ\s+(?:реклам|маркетинг|продаж)|приймальн|канцелярі|інтернет[- ]магазин|служб\w*\s+підтримк|загальн\w*\s+контакт|office|reception|call.cent",re.I)
        for a in soup.select("a[href^='tel:']"):
            block=a.parent.get_text(" ",strip=True) if a.parent else ""
            if len(block)<=180 and org_context.search(block):
                add(phones,phone(unquote(a["href"][4:])))
        org_label=re.compile(r"^(?:телефон(?:и)?(?:\s+(?:офісу|приймальні|магазину|редакції|відділу продажу|відділу реклами|служби підтримки))?|тел\.?|phone|telephone|контактн(?:ий|і)\s+телефон(?:и)?|кол[- ]?центр|call\s*cent(?:er|re)|приймальня|рецепція|відділ продажу|загальні контакти|офіс)\s*[:：]?\s*$",re.I)
        number_pattern=re.compile(r"(?<!\d)(?:\+?38[\s().-]*)?0(?:[\s().-]*\d){9}(?!\d)")
        for tag in soup.find_all(["p","li","div","td","dt","dd","span","strong","b","label"]):
            if tag.find(["p","li","div","td","dt","dd"]):
                continue
            txt=tag.get_text(" ",strip=True)
            if len(txt)>120:
                continue
            m=re.match(r"^([^:：]{2,45})[:：]\s*(.+)$",txt)
            if m and org_label.fullmatch(m.group(1).strip()):
                for val in number_pattern.findall(m.group(2)):
                    add(phones,phone(val))
            elif org_label.fullmatch(txt):
                sibling=tag.find_next_sibling()
                if sibling:
                    value=sibling.get_text(" ",strip=True)
                    if len(value)<100 and re.fullmatch(r"[+0-9\s().,;/-]+",value):
                        for val in number_pattern.findall(value):
                            add(phones,phone(val))
    # Existing role mailbox can also be visible plain text, not just a mailto link.
    for v in EMAIL.findall(soup.get_text(" ",strip=True)):
        add(emails,generic_email(v,known))
    txt=soup.get_text(" ",strip=True)
    for c in CITIES:
        if re.search(r"(?:м\.\s*|місто\s+)"+re.escape(c)+r"\b",txt,re.I):
            add(cities,c)
    return emails,phones,cities

ABOUT = re.compile(r"про нас|про компанію|про організацію|про установу|about(?:[-_/ ]us)?|whoweare|хто ми|історія|наша діяльність",re.I)
PROMO = re.compile(r"головна сторінка|home page|homepage|ласкаво просимо|вітаємо|найкращ|найбільш|провідн|лідер|унікальн|знижк|купити|замовляй|доставк|підписуйт|зв[’'ʼ]?яжіться|контактна інформація|офіційний сайт|всі права|cookie|акційн|будемо раді|ваш надійний",re.I)
ANIMAL = re.compile(r"парк\s+(?:диких\s+)?(?:хижак|тварин)|реабілітаці\w*\s+(?:диких\s+)?тварин|зоо(?:парк|центр)|wildlife\s+(?:park|rehabilitation)|animal\s+rehabilitation",re.I)
HUMAN_REHAB = re.compile(r"пацієнт|людей|людин|осіб|медичн|фізичн\w+\s+терап|ерготерап|фізіотерап|реабілітаці\w*\s+ветеран|patient|physiotherapy",re.I)
CATEGORY_RULES = {
    "ART-01": r"(?:художн\w*\s+(?:матеріал|товар)|товар\w*\s+для\s+творчост|art supplies)",
    "ART-02": r"фототехнік|фотоапарат|фотоаксесуар|camera shop",
    "ART-05": r"галере\w*\s+мистецтв|мистецьк\w*\s+галере|art gallery",
    "ART-06": r"\bмузе[йюїє]|museum",
    "ART-07": r"культурно[- ]громадськ\w*\s+центр|культурн\w*\s+центр|cultural cent",
    "ART-10": r"видавництв|книговидан|publishing house|book publisher",
    "ART-11": r"книгарн|книжков\w*\s+(?:інтернет[- ])?магазин|bookstore",
    "ART-13": r"\bтеатр|theatre|theater",
    "ART-20": r"ювелірн\w*\s+(?:вироб|прикрас|бренд|магазин)|jewelry",
    "EDU-01": r"\bуніверситет|university",
    "EDU-02": r"\bколедж|college",
    "EDU-07": r"науково[- ]дослідн|дослідницьк\w*\s+інститут|research institute|ндіпроект",
    "EDU-08": r"академі\w*\s+наук|науков\w*\s+товариств|academy of science",
    "FIN-01": r"\bбанк(?:у|ом|ів|и)?\b|bank",
    "FIN-02": r"міжнародн\w*\s+банк|international bank",
    "FIN-07": r"страхов\w*\s+компані|insurance company",
    "FIN-09": r"фінтех|fintech|фінансов\w*\s+технолог",
    "MED-03": r"інформаційн\w*\s+(?:портал|ресурс)|фінансов\w*\s+портал|портал\s+про|news portal|медіа\s+про",
    "NGO-11": r"ресурсн\w*\s+центр.{0,45}(?:громадськ|ngo|го\b)|центр\s+підтримки\s+громадськ",
    "DEV-07": r"реабілітаційн\w*\s+центр|rehabilitation cent",
    "NGO-01": r"громадськ\w*\s+організаці|\bГО\s+[«\"\\w]|non.?governmental organization|civil society organization",
    "NGO-02": r"благодійн\w*\s+організаці|charitable organization",
    "NGO-03": r"благодійн\w*\s+фонд|charitable foundation",
    "NGO-10": r"аналітичн\w*\s+центр|think tank",
    "BUS-01": r"бізнес[- ]асоціац|business association",
    "BUS-06": r"коворкінг|coworking",
    "BUS-07": r"консалтинг|consulting",
    "BUS-08": r"юридичн\w*\s+(?:компані|фірм|послуг)|адвокатськ\w*\s+об.єднан|law firm|legal services",
    "BUS-09": r"бухгалтерськ\w*\s+(?:компані|послуг|аутсорсинг)|accounting services",
    "BUS-10": r"аудиторськ\w*\s+(?:компані|фірм|послуг)|audit firm|audit services",
    "BUS-11": r"рекрутинг|кадров\w*\s+агенц|recruitment agency",
    "ART-14": r"дизайнерськ\w*\s+студі|design studio",
    "ART-15": r"архітектурн\w*\s+(?:бюро|студі)|architecture studio",
    "MED-05": r"\bPR[- ]агенц|public relations agency",
    "MED-06": r"\bSMM[- ]агенц|social media agency",
    "MED-07": r"маркетингов\w*\s+(?:агенц|компані)|marketing agency",
    "MED-08": r"відеопродакшн|медіапродакшн|video production",
    "MED-17": r"поліграфічн\w*\s+(?:компані|послуг|підприємств)|друкарн|printing house",
    "NGO-04": r"громадськ\w*\s+спілк|public union",
    "DEV-12": r"енергетичн\w*\s+компані|energy company|постачальник\s+електроенергії",
    "MED-04": r"рекламн\w*\s+агенц|advertising agency|зовнішн\w*\s+реклам",
    "MED-11": r"\bIT[- ]компані|розробк\w*\s+програмн|software development",
    "EDU-04": r"бізнес[- ]школ|business school",
    "EDU-06": r"онлайн[- ]освіт|освітн\w*\s+платформ|edtech|online education",
    "DEV-11": r"охорон\w*\s+(?:довкілля|природи)|екологічн\w*\s+організаці|environmental organization",
    "DEV-08": r"ветеранськ\w*\s+організаці|ветеранськ\w*\s+спілк|veteran organization",
}
NEUTRAL_DESCRIPTIONS = {
    "ART-01":"Магазин художніх матеріалів і товарів для творчості.",
    "ART-02":"Магазин фототехніки та супутніх товарів для фотографії.",
    "ART-05":"Мистецька галерея, що експонує твори мистецтва.",
    "ART-06":"Музей, що представляє музейні колекції та експозиції.",
    "ART-07":"Культурний центр, що працює у сфері культури.",
    "ART-10":"Видавництво, що працює у сфері книговидання.",
    "ART-11":"Книгарня, що спеціалізується на продажу книжок.",
    "ART-13":"Театр, що працює у сфері сценічного мистецтва.",
    "EDU-01":"Заклад вищої освіти університетського типу.",
    "EDU-02":"Коледж, що надає освітні послуги.",
    "EDU-07":"Установа, що здійснює науково-дослідну діяльність.",
    "EDU-08":"Наукова організація академічного спрямування.",
    "FIN-01":"Банк, що надає банківські послуги.",
    "FIN-02":"Банк міжнародного спрямування.",
    "FIN-07":"Компанія, що надає страхові послуги.",
    "FIN-09":"Компанія, що працює у сфері фінансових технологій.",
    "MED-03":"Тематичний інформаційний ресурс.",
    "DEV-07":"Центр, що надає послуги реабілітації людям.",
}

def clean_text(value):
    value=html.unescape(html.unescape(str(value or "")))
    value=BeautifulSoup(value,"html.parser").get_text(" ",strip=True) if re.search(r"<[a-zA-Z/]",value) else value
    value="".join(ch if (unicodedata.category(ch)[0] in "LNPMZ" or ch in "+&") else " " for ch in value)
    return re.sub(r"\s+"," ",value).strip()

def neutral_sentence(value):
    value=clean_text(value)
    # Protect common abbreviations from accidental truncation.
    value=re.sub(r"\b(?:м|ім|вул|тов|дп|ат)\.\s*",lambda m:m.group(0).replace(".",""),value,flags=re.I)
    for line in re.split(r"(?<=[.!?])\s+",value):
        line=line.strip(" .!?;:–—")
        if (35<=len(line)<=200 and re.search(r"[а-яіїєґ]",line,re.I)
                and not PROMO.search(line) and not EMAIL.search(line)
                and not re.search(r"\d{6,}|https?://|\b\d{1,3}\s*%|[!?]",line)
                and not re.search(r"\b(?:в|у|з|та|і|й|на|для|м|ім)$",line,re.I)):
            return line+"."
    return ""

def site_evidence(soup,about=False):
    pieces=[]
    candidates=[]
    for obj in structured(soup):
        for k in ("name","description"):
            value=obj.get(k)
            if isinstance(value,str):
                pieces.append(clean_text(value)[:400])
                if k=="description":
                    candidates.append(value)
    for selector in ('meta[property="og:description"]','meta[name="description"]','meta[property="og:title"]','title','h1'):
        node=soup.select_one(selector)
        if node:
            value=node.get("content","") or node.get_text(" ",strip=True)
            pieces.append(clean_text(value)[:400])
            if "description" in selector:
                candidates.append(value)
    if about:
        for node in soup.select("main p, article p, [role='main'] p, .about p, .content p, .entry-content p")[:18]:
            value=node.get_text(" ",strip=True)
            if 35<=len(value)<=600:
                pieces.append(clean_text(value)[:400])
                candidates.append(value)
    return " | ".join(pieces)[:3500],next((line for v in candidates if (line:=neutral_sentence(v))),"")

def site_description(soup):
    return site_evidence(soup)[1]

def category_match(code, text, query):
    if code=="DEV-07":
        return bool(re.search(CATEGORY_RULES[code],text,re.I) and HUMAN_REHAB.search(text) and not ANIMAL.search(text))
    if code in CATEGORY_RULES:
        return bool(re.search(CATEGORY_RULES[code],text,re.I))
    # Every meaningful query token must match; never a single generic word from a multiword category.
    words=re.findall(r"[а-яіїєґa-z0-9]+",query.casefold())
    stems=[w[:max(3,len(w)-3)] for w in words if len(w)>=3]
    return bool(stems) and all(re.search(r"\b"+re.escape(w),text.casefold()) for w in stems)

def classify_general(name,result,categories):
    """Discover first, then verify identity and activity on the official site."""
    evidence=result.get("evidence",("",""))[0]
    if not evidence:
        return "", "no_site_profile_evidence"
    if EXCLUDED.search(name+" "+evidence) or ANIMAL.search(name+" "+evidence):
        return "", "excluded_direction"
    stop={"центр","компанія","організація","україна","український","українська","офіційний","сайт","магазин","державний","національний","фонд","благодійний","школа","університет","послуги","товари","official","company","ukraine","center"}
    tokens=[t for t in re.findall(r"[а-яіїєґa-z0-9]+",name.casefold()) if len(t)>=3 and t not in stop]
    if not tokens or not any(key(t) in key(evidence) for t in tokens):
        return "", "broad_identity_unconfirmed"
    matched=[]
    for cat in categories:
        code=cat["code"]
        # Generic mentions do not prove grantmaking or procurement activity.
        if code in ("NGO-17","NGO-18","NGO-19","NGO-20","FIN-11","DEV-14"):
            continue
        if not category_match(code,evidence,cat["query"]):
            continue
        words=re.findall(r"[а-яіїєґa-z0-9]+",cat["query"].casefold())
        name_match=category_match(code,name,cat["query"])
        if code not in CATEGORY_RULES and len([w for w in words if len(w)>=3])<2 and not name_match:
            continue
        matched.append(((4 if name_match else 0)+(2 if code in CATEGORY_RULES else 0),cat))
    if not matched:
        return "", "outside_classifier"
    best=max(score for score,cat in matched)
    winners=[cat for score,cat in matched if score==best]
    if len(winners)>1:
        return "", "broad_category_ambiguous"
    return winners[0]["label"],"broad_confirmed"

def classify_candidate(name, profile, result, categories):
    if profile==GENERAL_PROFILE:
        return classify_general(name,result,categories)
    by_label={c["label"]:c for c in categories}
    cat=by_label.get(profile)
    if not cat:
        return "", "unknown_category"
    evidence=result.get("evidence",("",""))[0]
    if not evidence:
        return "", "no_site_profile_evidence"
    combined=name+" "+evidence
    if cat["code"]=="DEV-07" and ANIMAL.search(combined):
        return "", "animal_not_human_rehabilitation"
    # Correct high-confidence disambiguations only; otherwise require the proposed category to be supported.
    overrides=[]
    if cat["code"]=="NGO-11" and re.search(CATEGORY_RULES["ART-07"],combined,re.I) and not re.search(CATEGORY_RULES["NGO-11"],evidence,re.I):
        overrides.append("ART-07")
    if cat["code"]=="FIN-09" and re.search(r"фінансов\w*\s+портал|портал\s+про\s+фінанс",evidence,re.I):
        overrides.append("MED-03")
    if cat["code"]=="EDU-01" and re.search(r"\bколедж\b",name,re.I):
        overrides.append("EDU-02")
    for code in overrides:
        match=next((c for c in categories if c["code"]==code),None)
        if match and category_match(code,evidence,match["query"]):
            return match["label"],"corrected"
    if category_match(cat["code"],evidence,cat["query"]):
        return profile,"confirmed"
    name_tokens=[t for t in re.findall(r"[а-яіїєґa-z0-9]+",name.casefold()) if len(t)>=4]
    generic={"центр","компанія","організація","україна","український","українська","національний","державний","імені","академія","університет"}
    distinctive=[t for t in name_tokens if t not in generic]
    identity=bool(distinctive and any(re.search(r"\b"+re.escape(t[:max(4,len(t)-2)]),evidence.casefold()) for t in distinctive))
    if identity and cat["code"]!="DEV-07" and category_match(cat["code"],name,cat["query"]):
        return profile,"corroborated"
    alternatives=[c for c in categories if c["code"] in CATEGORY_RULES and c["code"]!="DEV-07" and category_match(c["code"],name,c["query"]) and category_match(c["code"],evidence,c["query"])]
    if len(alternatives)==1:
        return alternatives[0]["label"],"corrected"
    return "", "category_unconfirmed"

def description_for(profile, result, category):
    code=category["code"]
    text,url=result.get("description",("",""))
    # Require the description itself to substantiate the assigned profile.
    if text and neutral_sentence(text) and category_match(code,text,category["query"]) and not (code=="DEV-07" and ANIMAL.search(text)):
        return text,url,"Нейтральний опис з офіційного сайту"
    ev_url=result.get("evidence",("",""))[1]
    return NEUTRAL_DESCRIPTIONS.get(code,f"Основний підтверджений напрям діяльності — {profile.lower()}."),ev_url,"Стислий опис за підтвердженим профілем; деталі не додавалися"

def find_contact(session,site,known=""):
    if not site or not safe_url(site):
        return {},False
    pages=[site]
    root=urlsplit(site)
    home=f"{root.scheme}://{root.netloc}/"
    if site!=home:
        pages.append(home)
    fallback=[urljoin(home,x) for x in ("contacts/","kontakty/","contact/","about/","ua/contacts/","uk/contacts/")]
    out={}
    fetched=False
    visited=set()
    while pages and len(visited)<8:
        url=pages.pop(0)
        if url in visited:
            continue
        visited.add(url)
        response=fetch(session,url,site)
        if response is None or response.status_code!=200 or "html" not in response.headers.get("content-type","").lower():
            continue
        fetched=True
        soup=BeautifulSoup(response.content,"html.parser")
        e,p,c=extract(soup,known,contact_page=bool(CONTACT.search(urlsplit(response.url).path)))
        path=urlsplit(response.url).path
        is_about=bool(ABOUT.search(path)) and not CONTACT.search(path)
        is_contact=bool(CONTACT.search(path))
        evidence,description=site_evidence(soup,about=is_about)
        if evidence and (not is_contact or "evidence" not in out):
            previous,prev_url=out.get("evidence",("",""))
            out["evidence"]=((evidence+" | "+previous)[:7000],response.url)
        if description and not is_contact and ("description" not in out or is_about):
            out["description"]=(description,response.url)
        if e and "email" not in out:
            out["email"]=(known if known and any(email_key(x)==email_key(known) for x in e) else e[0],response.url)
        if p and "phone" not in out:
            out["phone"]=("; ".join(p[:3]),response.url)
        if c and "city" not in out:
            out["city"]=("; ".join(c[:3]),response.url)
        if all(k in out for k in ("email","phone","evidence","description")) and len(visited)>=3 and not any(ABOUT.search(urlsplit(u).path) and not CONTACT.search(urlsplit(u).path) for u in pages):
            break
        for a in soup.select("a[href]"):
            if CONTACT.search(a.get_text(" ",strip=True)) or CONTACT.search(a["href"]) or ABOUT.search(a.get_text(" ",strip=True)) or ABOUT.search(a["href"]):
                u=urljoin(response.url,a["href"]).split("#")[0]
                if host(u)==host(site) and u not in visited and u not in pages and urlsplit(u).scheme in ("http","https"):
                    if ABOUT.search(urlsplit(u).path) and not CONTACT.search(urlsplit(u).path):
                        pages.insert(0,u)
                    elif CONTACT.search(urlsplit(u).path):
                        pages.insert(0,u)
                    else:
                        pages.append(u)
        if not pages and ("phone" not in out or "email" not in out):
            pages.extend(u for u in fallback if u not in visited)
        time.sleep(.3)
    return out,fetched

# Curated official entry points, independently checked as public organization sites.
# Contacts themselves are obtained only from the official site by find_contact.
SEEDS=[
    ("АЗУР","ART-01","https://azur.com.ua/kontakty-ua"),
    ("Akvarel","ART-01","https://akvarel.com/krivii-rig/about"),
    ("Raphael","ART-01","https://raph.com.ua/"),
    ("Видавництво Старого Лева","ART-10","https://starylev.com.ua/contact"),
    ("Наш Формат","ART-10","https://nashformat.ua/contacts"),
    ("Ранок","ART-10","https://www.ranok.com.ua/"),
    ("Мистецький арсенал","ART-07","https://artarsenal.in.ua/kontakty/"),
    ("Києво-Могилянська бізнес-школа","EDU-04","https://kmbs.ua/ua/contacts"),
    ("Центр демократії та верховенства права","NGO-10","https://cedem.org.ua/who-we-are/contacts/"),
    ("ПУМБ","FIN-01","https://about.pumb.ua/info"),
    ("Райффайзен Банк","FIN-01","https://raiffeisen.ua/kontakty"),
    ("SoftServe Business Systems","MED-11","https://softservebs.com/ua/contact-us/"),
    ("Sigma Software","MED-11","https://sigma.software/about/our-offices-and-contacts?country=Ukraine"),
    # Publisher association public member list: candidate websites only.
    ("Фоліо","ART-10","https://folio.com.ua/"),
    ("АДЕФ-Україна","ART-10","https://www.adef.com.ua/"),
    ("Ніка-центр","ART-10","https://www.nika-centre.kiev.ua/"),
    ("BookChef","ART-10","https://bookchef.ua/"),
    ("Знання України","ART-10","https://www.znannia.info/"),
    ("Art Nation Publishing","ART-10","https://artnationpublishing.com/"),
    ("ДивоГра","ART-10","https://www.dyvogra.com/"),
    ("Гімназія","ART-10","https://www.gymnasia.com.ua/"),
    ("Форум видавців","ART-09","https://bookforum.ua/"),
    ("Книгоноша","ART-10","https://www.knigonosha.com/"),
    ("Медицина","ART-10","https://www.medpublish.com.ua/"),
    ("Грамота","ART-10","https://www.gramota.kiev.ua/"),
    ("Весна","ART-10","https://vesna-books.com.ua/"),
    ("Авіаз","ART-10","https://www.aviaz.com.ua/"),
    ("Академія","ART-10","https://www.academia-pc.com.ua/"),
    ("Балтія-Друк","ART-10","https://www.baltia.com.ua/"),
    ("Арій","ART-10","https://www.ariy.com.ua/"),
    ("Букрек","ART-10","https://www.bukrek.net/"),
    ("Оріон","ART-10","https://www.orioncentr.com.ua/"),
    ("ПЕТ","ART-10","https://petbooks.com.ua/"),
    ("Знання","ART-10","https://www.znannia.com.ua/"),
    ("Підручники і посібники","ART-10","https://www.pp-books.com.ua/"),
    ("Саміт-книга","ART-10","https://sbook.com.ua/"),
    ("Перун","ART-10","https://perun.com.ua/"),
    ("Видавничий дім Освіта","ART-10","https://www.osvita-dim.com.ua/"),
    # BISC public member list; candidate official websites, not confirmed contacts.
    ("Бізнес-школа Smart People","EDU-04","https://smartpeople.ua/"),
    ("Клуб Ділових Людей Україна","BUS-03","https://bc-club.org.ua/"),
    ("Київська торгово-промислова палата","BUS-02","https://kiev-chamber.org.ua/"),
    ("Business People Club","BUS-03","https://bpc.in.ua/"),
    ("Дніпропетровська торгово-промислова палата","BUS-02","https://dcci.ua/"),
    ("PPV Knowledge Networks","DEV-01","https://www.ppv.net.ua/"),
    ("Чернігівська регіональна торгово-промислова палата","BUS-02","https://www.chamber.cn.ua/"),
    ("Донецька торгово-промислова палата","BUS-02","https://donetskcci.com/"),
    ("Миколаївський регіональний центр підтримки бізнесу","BUS-15","https://biz.mk.ua/"),
    ("Харківська торгово-промислова палата","BUS-02","https://www.kcci.kharkov.ua/uk"),
    ("Агенція сталого розвитку ASTAR","DEV-01","https://www.astar.agency/"),
    # APITU historical directory: each website must still pass current official-site verification.
    ("e-consulting","MED-13","https://crm.ua/"),
    ("IT-Solutions","MED-11","https://it-solutions.ua/"),
    ("KPMG Україна","BUS-10","https://kpmg.ua/"),
    ("Softico","MED-11","https://www.softico.com.ua/"),
    ("Soft Xpansion Ukraine","MED-16","https://www.sx-ua.com/"),
    ("TechExpert","MED-11","https://www.techexpert.ua/"),
    ("VERNA","MED-11","https://www.verna.com.ua/"),
    ("Juscutum","BUS-08","https://juscutum.com/uk"),
    ("EDG Group","MED-11","https://www.edg.com.ua/"),
    ("ELKO","MED-11","https://www.elko.kiev.ua/"),
    ("ERC","MED-11","https://www.erc.ua/"),
    ("MUK","MED-11","https://www.muk.ua/"),
    ("Navigator","MED-11","https://www.navigator.ua/"),
    ("SI BIS","MED-11","https://www.sibis.com.ua/"),
    ("MONT","MED-11","https://www.mont.ua/"),
    ("Competera","MED-12","https://www.competera.com.ua/"),
]

DIRECTORY_SOURCES=(
    ("https://vboabu.org.ua/abumembers","charity"),
    ("https://upba.org.ua/index.php/uk/upa/vydavnytstva","publishers"),
)

def directory_links(soup, base, kind, labels_by_code):
    # Only organization names and candidate official URLs; no contacts from directories.
    leads=[]
    def add(name,site,code):
        name=re.sub(r"\s+"," ",name).strip(" ;.").strip()
        if not name or len(name)>200 or code not in labels_by_code or EXCLUDED.search(name+" "+site):
            return
        if not site.startswith(("http://","https://")) or host(site)==host(base) or not host(site) or any(host(site)==s or host(site).endswith("."+s) for s in SOCIAL):
            return
        leads.append((None,name,labels_by_code[code],"",site,[""]*10))
    if kind=="charity":
        for a in soup.select("a[href]"):
            name=a.get_text(" ",strip=True)
            if re.search(r"благодійн\w*\s+фонд",name,re.I):
                code="NGO-03"
            elif re.search(r"благодійн\w*\s+організаці",name,re.I):
                code="NGO-02"
            elif re.search(r"ресурсн\w*\s+центр",name,re.I):
                code="NGO-11"
            elif re.search(r"громадськ\w*\s+організаці",name,re.I):
                code="NGO-01"
            else:
                continue
            add(name,urljoin(base,a["href"]),code)
    elif kind=="publishers":
        for heading in soup.select("h2,h3,h4"):
            if not heading.select_one("a[href]"):
                continue
            name=heading.get_text(" ",strip=True)
            for node in heading.find_all_next(["h2","h3","h4","a"],limit=12):
                if node.name in ("h2","h3","h4"):
                    break
                url=urljoin(base,node.get("href",""))
                # The member directory displays the official website as a literal URL.
                if re.match(r"^(https?://|www\.)",node.get_text(" ",strip=True),re.I):
                    add(name,url,"ART-10")
                    break
    seen=set()
    return [x for x in leads if not (host(x[4]) in seen or seen.add(host(x[4])))]

def directory_candidates(session, labels_by_code):
    result=[]
    for url,kind in DIRECTORY_SOURCES:
        response=fetch(session,url,url)
        if response is not None and response.status_code==200 and "html" in response.headers.get("content-type","").lower():
            result.extend(directory_links(BeautifulSoup(response.content,"html.parser"),response.url,kind,labels_by_code))
        time.sleep(.4)
    return result

# Discovery uses organization names and candidate website URLs only.
# No map phone/email/address/coordinate fields are copied into the CRM.
OSM_CENTERS=(
    (50.45,30.52),(49.84,24.03),(49.99,36.23),(46.48,30.73),
    (48.46,35.05),(47.84,35.14),(49.23,28.47),(49.59,34.55),
    (50.91,34.80),(51.50,31.29),(49.44,32.06),(50.25,28.66),
    (50.62,26.25),(50.75,25.33),(49.55,25.59),(48.92,24.71),
    (48.62,22.30),(49.42,26.99),(48.29,25.94),(48.51,32.26),
    (46.98,31.99),(49.07,33.42),(47.91,33.39),(48.68,26.58),
)
OSM_API="https://overpass-api.de/api/interpreter"
WDQS_API="https://query.wikidata.org/sparql"

def general_lead(name,site,source):
    name=re.sub(r"\s+"," ",str(name or "")).strip()
    site=str(site or "").strip()
    if site.startswith("www."):
        site="https://"+site
    if not name or len(name)>200 or not site or len(site)>1500 or EXCLUDED.search(name+" "+site):
        return None
    try:
        p=urlsplit(site)
        h=host(site)
        if p.scheme not in ("http","https") or not h or p.username or p.password or p.port not in (None,80,443):
            return None
        if ";" in site or any(h==s or h.endswith("."+s) for s in SOCIAL):
            return None
    except ValueError:
        return None
    old=[""]*10
    old[9]=source
    return (None,name,GENERAL_PROFILE,"",site,old)

def osm_bbox(day):
    lat,lon=OSM_CENTERS[day%len(OSM_CENTERS)]
    tile=(day//len(OSM_CENTERS))%9
    lat+=(tile//3-1)*.065
    lon+=(tile%3-1)*.10
    return f"{lat-.0325:.4f},{lon-.05:.4f},{lat+.0325:.4f},{lon+.05:.4f}"

def osm_leads(session,day):
    bbox=osm_bbox(day)
    selector='[~"^(office|shop|amenity|craft|tourism|leisure|healthcare)$"~"."]'
    query=f'[out:json][timeout:25][bbox:{bbox}];(nwr["name"]["website"]{selector};nwr["name"]["contact:website"]{selector};);out tags 1400;'
    response=session.get(OSM_API,params={"data":query},timeout=(6,35))
    response.raise_for_status()
    result=[]
    for item in response.json().get("elements",[]):
        tags=item.get("tags",{})
        typ=item.get("type")
        ident=item.get("id")
        if typ not in ("node","way","relation") or not isinstance(ident,int):
            continue
        lead=general_lead(tags.get("name:uk") or tags.get("name"),tags.get("website") or tags.get("contact:website"),f"https://www.openstreetmap.org/{typ}/{ident}")
        if lead:
            result.append(lead)
    return result

def wikidata_general_leads(session,day):
    offset=(day%16)*400
    query=f"""SELECT DISTINCT ?item ?site ?name WHERE {{
      ?item wdt:P17 wd:Q212; wdt:P856 ?site; wdt:P31 ?kind; rdfs:label ?name.
      ?kind wdt:P279* wd:Q43229.
      FILTER(LANG(?name)="uk")
    }} ORDER BY ?item ?site LIMIT 400 OFFSET {offset}"""
    response=session.get(WDQS_API,params={"query":query,"format":"json"},headers={"Accept":"application/sparql-results+json"},timeout=(6,35))
    response.raise_for_status()
    result=[]
    for binding in response.json().get("results",{}).get("bindings",[]):
        source=binding.get("item",{}).get("value","")
        if not re.fullmatch(r"https?://www\.wikidata\.org/entity/Q[1-9]\d*",source):
            continue
        lead=general_lead(binding.get("name",{}).get("value",""),binding.get("site",{}).get("value",""),source)
        if lead:
            result.append(lead)
    return result

# Independent public organization directories, no credentials or paid search API.
# Read names and explicitly linked websites only. Never copy directory contact fields.
INDEPENDENT_DIRECTORIES=(
    ("https://eba.com.ua/members/","eba"),
    ("https://uaculture.ucf.in.ua/organisations/","culture"),
    ("https://itukraine.org.ua/members/","it"),
    ("https://kibit.edu.ua/partnery/","education"),
    ("https://ubi.org.ua/uk/organization/partners","partners"),
    ("https://kyivbuild.com.ua/visitors/exhib-list","exhibitors"),
    ("https://www.clusters.org.ua/map_12.html","clusters"),
)
PROFILE_PREFIX={"eba":"/member/","culture":"/organisations/","it":"/members/"}
LINK_LABEL=re.compile(r"^(?:(?:https?://|www\.)\S+|(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/\S*)?|(?:офіційн\w+\s+)?(?:веб[- ]?сайт|сайт(?: партнера| компанії| організації)?|website|web site)(?:\s*:)?|перейти на сайт)$",re.I)
NO_LEAD_NAME=re.compile(r"^(?:детальніше|сайт|website|контакти|партнери|головна|читати далі|learn more|read more|поділитися|приєднатись|facebook|instagram|linkedin|youtube|email|всі|усі)$",re.I)

def listed_site(a,base):
    try:
        url=urljoin(base,a.get("href",""))
        p=urlsplit(url)
        if p.scheme not in ("http","https") or not host(url) or host(url)==host(base):
            return ""
        if re.search(r"\.(?:pdf|docx?|xlsx?|zip|jpg|png|svg)(?:$|\?)",p.path,re.I):
            return ""
        return url
    except ValueError:
        return ""

def directory_profile_links(soup,base,kind):
    prefix=PROFILE_PREFIX.get(kind)
    if not prefix:
        return []
    seen=set()
    result=[]
    for a in soup.select("a[href]"):
        url=urljoin(base,a["href"]).split("#")[0].split("?")[0]
        if host(url)!=host(base):
            continue
        path=urlsplit(url).path
        tail=path.removeprefix(prefix).strip("/")
        if not path.startswith(prefix) or not tail or "/" in tail or tail in ("page","category","partners","filter"):
            continue
        if url not in seen:
            seen.add(url)
            result.append(url)
    return result

def profile_leads(soup,base):
    title=soup.select_one("main h1, article h1, h1")
    if not title:
        return []
    name=title.get_text(" ",strip=True)
    if NO_LEAD_NAME.fullmatch(name):
        return []
    # A link must be explicitly labelled as the organization's website
    # or display its actual domain. Other external references are ignored.
    result=[]
    for a in soup.select("a[href]"):
        site=listed_site(a,base)
        if not site:
            continue
        label=a.get_text(" ",strip=True)
        context=a.parent.get_text(" ",strip=True) if a.parent else ""
        if not (LINK_LABEL.fullmatch(label) or (len(context)<220 and re.match(r"^(?:сайт|веб[- ]?сайт|website)\s*:",context,re.I))):
            continue
        lead=general_lead(name,site,base)
        if lead:
            result.append(lead)
    # Ambiguous websites must be verified downstream; don't grab arbitrary external links.
    return result[:3]

def direct_directory_leads(soup,base,kind):
    result=[]
    def add(name,site):
        name=re.sub(r"\s+"," ",name).strip()
        if not name or NO_LEAD_NAME.fullmatch(name) or EMAIL.search(name):
            return
        lead=general_lead(name,site,base)
        if lead:
            result.append(lead)
    if kind in ("exhibitors","clusters"):
        # Known table structure: organization and website columns only.
        for tr in soup.select("tr"):
            cells=tr.find_all("td",recursive=False)
            if kind=="exhibitors" and len(cells)>=5:
                if "україн" not in cells[2].get_text(" ",strip=True).casefold():
                    continue
                name=cells[0].get_text(" ",strip=True)
                website=cells[4]
            elif kind=="clusters" and len(cells)>=7:
                name=cells[1].get_text(" ",strip=True)
                website=cells[6]
            else:
                continue
            for a in website.select("a[href]"):
                if site:=listed_site(a,base):
                    add(name,site)
                    break
            else:
                value=website.get_text(" ",strip=True)
                if LINK_LABEL.fullmatch(value):
                    add(name,value if value.startswith(("http://","https://")) else "https://"+value)
    elif kind=="education":
        for a in soup.select("a[href]"):
            if not re.search(r"сайт\s+партнера",a.get_text(" ",strip=True),re.I):
                continue
            site=listed_site(a,base)
            if not site:
                continue
            # Nearest card heading rather than a navigation or footer link.
            for node in list(a.parents)[:6]:
                titles=node.select("h2,h3,h4")
                if len(titles)==1:
                    add(titles[0].get_text(" ",strip=True),site)
                    break
    elif kind=="partners":
        for a in soup.select("main a[href],article a[href],.content a[href],.entry-content a[href]"):
            site=listed_site(a,base)
            if site and not a.find_parent(["header","footer","nav"]):
                add(a.get_text(" ",strip=True),site)
    seen=set()
    return [x for x in result if not (host(x[4]) in seen or seen.add(host(x[4])))]

def independent_candidates(session,day):
    result=[]
    counts={}
    for base,kind in INDEPENDENT_DIRECTORIES:
        count=0
        response=fetch(session,base,base)
        if response is None or response.status_code!=200 or "html" not in response.headers.get("content-type","").lower():
            counts[kind]={"status":"unavailable_or_disallowed","leads":0}
            continue
        soup=BeautifulSoup(response.content,"html.parser")
        # Only one directory page plus a bounded rotating batch of public detail pages.
        if kind in PROFILE_PREFIX:
            links=directory_profile_links(soup,response.url,kind)
            budget=25
            chosen=rotate(links,(day//1)*budget)[:budget]
            successful=0
            for link in chosen:
                time.sleep(.5)
                detail=fetch(session,link,base)
                if detail is None or detail.status_code!=200 or "html" not in detail.headers.get("content-type","").lower():
                    continue
                successful+=1
                leads=profile_leads(BeautifulSoup(detail.content,"html.parser"),detail.url)
                count+=len(leads)
                result.extend(leads)
            counts[kind]={"status":"ok" if successful else "no_profile_pages","profiles_found":len(links),"profiles_checked":successful,"leads":count}
        else:
            leads=direct_directory_leads(soup,response.url,kind)
            count=len(leads)
            result.extend(leads)
            counts[kind]={"status":"ok","leads":count}
        time.sleep(.4)
    print("CONTACT_INDEPENDENT_DISCOVERY",json.dumps(counts,sort_keys=True),flush=True)
    return result

def broad_candidates(session,day):
    # One bounded request per source. No repeated requests after throttling.
    queues=[]
    counts={}
    for source,fn in (("OSM",osm_leads),("Wikidata",wikidata_general_leads)):
        try:
            found=fn(session,day)
            counts[source]=len(found)
            if found:
                queues.append(deque(rotate(found,day)))
        except (requests.RequestException,ValueError,TypeError,KeyError) as exc:
            resp=getattr(exc,"response",None)
            counts[source]=0
            print("CONTACT_BROAD_SOURCE",source,type(exc).__name__,getattr(resp,"status_code",""),flush=True)
    result=[]
    while queues:
        for q in queues:
            result.append(q.popleft())
        queues=[q for q in queues if q]
    print("CONTACT_BROAD_DISCOVERY",json.dumps(counts,sort_keys=True),flush=True)
    return result

def rotate(seq, offset):
    return seq[offset%len(seq):]+seq[:offset%len(seq)] if seq else []

def balanced(items, day, coverage=None):
    groups=defaultdict(deque)
    for item in items:
        groups[item[2]].append(item)
    keys=rotate(sorted(groups),day)
    if coverage is not None:
        keys.sort(key=lambda k:coverage.get(k,0))
    result=[]
    while keys:
        for k in keys:
            result.append(groups[k].popleft())
        keys=[k for k in keys if groups[k]]
    return result

def canonical_profile(name, profile, labels):
    profile=profile.split(" — ",1)[-1].strip()
    if profile=="Університети" and re.search(r"\bколедж\b",name,re.I):
        profile="Коледжі"
    return profile if profile in labels else ""

def reference_candidates(api,meta,session,known_names,limit,labels,day):
    from catalog_research.run import load_categories, search_category
    props=next((s["properties"] for s in meta["sheets"] if s["properties"]["title"]=="Каталог організацій"),None)
    refs=[]
    if props:
        data=api.get(spreadsheetId=SID,ranges=[f"'Каталог організацій'!A1:C{props['gridProperties']['rowCount']}"],fields="sheets(data(rowData(values(formattedValue,note))) )".replace(" ","")).execute()
        for row in data["sheets"][0].get("data",[{}])[0].get("rowData",[])[1:]:
            cells=row.get("values",[])
            if len(cells)<2:
                continue
            name=cells[0].get("formattedValue","")
            profile=canonical_profile(name,cells[1].get("formattedValue",""),labels)
            match=re.search(r"\bQ[1-9][0-9]*\b",cells[0].get("note",""))
            if match and profile and name and key(name) not in known_names and not EXCLUDED.search(name+" "+profile):
                refs.append((match.group(0),name,profile))
    # Independent rotating discovery across ALL 115 categories, even if the reference sheet is stale.
    cats=load_categories()
    catgroups=defaultdict(list)
    for cat in cats:
        catgroups[cat["group"]].append(cat)
    queried=0
    for g,items in catgroups.items():
        for cat in rotate(items,day*5)[:5]:
            try:
                _,found=search_category(session,cat,offset=((day//max(1,(len(items)+4)//5))%5)*20,limit=20)
                queried+=1
                refs.extend((r["source_id"],r["title"],r["category"]) for r in found if key(r["title"]) not in known_names and not EXCLUDED.search(r["title"]+" "+r["category"]))
            except (requests.RequestException,RuntimeError,ValueError):
                break
            time.sleep(.3)
    seen=set()
    refs=[r for r in refs if not (r[0] in seen or seen.add(r[0])) and r[1].casefold()!=r[2].casefold()]
    # Rotate the source pool and use Wikidata's documented 50-entity maximum per request.
    # Retain diversity in the Wikidata lookup budget as well as the final website budget.
    by_profile=defaultdict(deque)
    for ref in rotate(refs,day):
        by_profile[ref[2]].append(ref)
    ordered=[]
    profiles=rotate(sorted(by_profile),day)
    while profiles and len(ordered)<max(50,limit*4):
        for profile in profiles:
            ordered.append(by_profile[profile].popleft())
            if len(ordered)>=max(50,limit*4):
                break
        profiles=[p for p in profiles if by_profile[p]]
    refs=ordered
    def claims(e,p):
        return [s.get("mainsnak",{}).get("datavalue",{}).get("value") for s in e.get("claims",{}).get(p,[]) if s.get("rank")!="deprecated"]
    result=[]
    for start in range(0,len(refs),50):
        batch=refs[start:start+50]
        try:
            response=session.get("https://www.wikidata.org/w/api.php",params={"action":"wbgetentities","ids":"|".join(r[0] for r in batch),"props":"claims","format":"json"},timeout=(5,15))
            if response.status_code in (429,503):
                break
            response.raise_for_status()
            entities=response.json().get("entities",{})
        except (requests.RequestException,ValueError):
            continue
        for qid,name,profile in batch:
            e=entities.get(qid,{})
            if any(isinstance(v,dict) and v.get("id")=="Q5" for v in claims(e,"P31")):
                continue
            ua=any(isinstance(v,dict) and v.get("id")=="Q212" for v in claims(e,"P17"))
            for site in claims(e,"P856"):
                if isinstance(site,str) and (ua or host(site).endswith(".ua")) and not EXCLUDED.search(site) and safe_url(site):
                    result.append((None,name,profile,"",site,[""]*10))
                    break
        time.sleep(.25)
    return result,queried,len(refs)

def eligible_new(result):
    # City is optional; an actual organizational phone and mailbox are mandatory.
    return all(result.get(k,("",))[0] for k in ("email","phone"))

def discover_one(item):
    i,name,profile,known,site,old=item
    with requests.Session() as session:
        session.headers["User-Agent"]=UA
        result,fetched=find_contact(session,site,known)
    return item,result,fetched

def read(api,sid,title,ran):
    return api.values().get(spreadsheetId=sid,range=f"'{title}'!{ran}").execute().get("values",[])
def pad(row,n):
    return list(row)+[""]*max(0,n-len(row))
def cell(value,note=""):
    return {"userEnteredValue":{"stringValue":str(value)},"note":note}
def state_key(mode,site):
    return mode+":"+hashlib.sha256(host(site).encode("utf-8")).hexdigest()

def load_state(api,meta):
    props=next((s["properties"] for s in meta["sheets"] if s["properties"]["title"]==STATE_TITLE),None)
    if props is None:
        res=api.batchUpdate(spreadsheetId=SID,body={"requests":[{"addSheet":{"properties":{"title":STATE_TITLE,"hidden":True,"gridProperties":{"rowCount":1000,"columnCount":6,"frozenRowCount":1}}}}]}).execute()
        props=res["replies"][0]["addSheet"]["properties"]
        api.values().update(spreadsheetId=SID,range=f"'{STATE_TITLE}'!A1:F1",valueInputOption="RAW",body={"values":[STATE_HEADER]}).execute()
    data=read(api,SID,STATE_TITLE,"A1:F"+str(props["gridProperties"]["rowCount"]))
    if not data or data[0]!=STATE_HEADER:
        raise ValueError("Unexpected contact history header")
    return props,data,{r[0]:pad(r,6) for r in data[1:] if r and r[0]}

def available_for_attempt(history,k,stamp):
    return k not in history or not history[k][1] or history[k][1]<=stamp

def state_requests(props,data,history,changes):
    idx={r[0]:i for i,r in enumerate(data) if i and r and r[0]}
    result=[]
    fresh=[]
    for k,row in changes.items():
        cells=[cell(v) for v in row]
        if k in idx:
            result.append({"updateCells":{"start":{"sheetId":props["sheetId"],"rowIndex":idx[k],"columnIndex":0},"rows":[{"values":cells}],"fields":"userEnteredValue"}})
        else:
            fresh.append({"values":cells})
    if fresh:
        end=len(data)+len(fresh)
        if end>props["gridProperties"]["rowCount"]:
            result.insert(0,{"appendDimension":{"sheetId":props["sheetId"],"dimension":"ROWS","length":max(500,end-props["gridProperties"]["rowCount"])}})
        result.append({"updateCells":{"start":{"sheetId":props["sheetId"],"rowIndex":len(data),"columnIndex":0},"rows":fresh,"fields":"userEnteredValue"}})
    return result

COLLECTION_SLOTS=(dt.time(9,30),dt.time(11,30),dt.time(14,30),dt.time(16,30))

def collection_slot(now):
    if now.weekday()>=5 or now.time()>=dt.time(19,0):
        return None
    return next((i for i in range(len(COLLECTION_SLOTS)-1,-1,-1) if now.time()>=COLLECTION_SLOTS[i]),None)

def select_balanced(items, limit, labels, day, coverage):
    grouped=defaultdict(list)
    for item in items:
        grouped[labels[item[2]].split("-")[0]].append(item)
    groups=rotate(sorted(grouped),day)
    group_counts=Counter()
    for profile,n in coverage.items():
        if profile in labels:
            group_counts[labels[profile].split("-")[0]]+=n
    groups.sort(key=lambda g:group_counts[g])
    queues={g:deque(balanced(grouped[g],day,coverage)) for g in groups}
    result=[]
    per_category=Counter()
    per_group=Counter()
    category_cap=max(12,(limit+11)//12)
    group_cap=max(25,(limit+3)//4)
    while groups and len(result)<limit:
        for g in list(groups):
            q=queues[g]
            while q and per_category[q[0][2]]>=category_cap:
                q.popleft()
            if not q or per_group[g]>=group_cap:
                groups.remove(g)
                continue
            x=q.popleft()
            result.append(x)
            per_category[x[2]]+=1
            per_group[g]+=1
            if len(result)>=limit:
                break
    return result

def select_for_research(items,limit,labels,day,coverage):
    broad=[x for x in items if x[2]==GENERAL_PROFILE]
    typed=[x for x in items if x[2] in labels]
    typed_budget=min(len(typed),limit//3) if broad else limit
    first_typed=select_balanced(typed,typed_budget,labels,day,coverage)
    result=first_typed+broad[:max(0,limit-len(first_typed))]
    selected={host(x[4]) for x in result}
    if len(result)<limit:
        remaining=[x for x in typed if host(x[4]) not in selected]
        result.extend(balanced(remaining,day,coverage)[:limit-len(result)])
    return result

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--limit",type=int,default=250,help="New candidate research budget, not an acceptance cap")
    p.add_argument("--enrich-limit",type=int,default=40)
    p.add_argument("--workers",type=int,choices=range(1,11),default=10)
    args=p.parse_args()
    from google.oauth2.service_account import Credentials
    from googleapiclient.discovery import build
    info=json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
    if info.get("client_email")!="ngo-grants-outreach@ngo-grants-outreach.iam.gserviceaccount.com" or os.environ["CRM_ID"]!=SID:
        raise ValueError("Unexpected CRM destination or service account")
    creds=Credentials.from_service_account_info(info,scopes=["https://www.googleapis.com/auth/spreadsheets"])
    api=build("sheets","v4",credentials=creds,cache_discovery=False).spreadsheets()
    meta=api.get(spreadsheetId=SID,fields="sheets(properties)").execute()
    props=next(s["properties"] for s in meta["sheets"] if s["properties"]["sheetId"]==WORKING_SHEET_ID)
    tab=props["sheetId"]
    working_title=props["title"]
    existing=read(api,SID,working_title,"A1:J"+str(props["gridProperties"]["rowCount"]))
    if existing[0]!=HEADER:
        raise ValueError("Unexpected contact table headers")
    from catalog_research.run import load_categories
    categories=load_categories()
    labels={x["label"]:x["code"] for x in categories}
    category_by_label={x["label"]:x for x in categories}
    archive=next(s["properties"] for s in meta["sheets"] if s["properties"]["sheetId"]==ARCHIVE_SHEET_ID)
    crm=read(api,SID,archive["title"],"A1:E"+str(archive["gridProperties"]["rowCount"]))
    if crm[0][:5]!=["ID","Організація","Сектор","Email","Раніше зазначене джерело"]:
        raise ValueError("Unexpected historical source headers")
    candidate_props=next(s["properties"] for s in meta["sheets"] if s["properties"]["title"]=="Кандидати")
    candidates=read(api,SID,"Кандидати","A1:F"+str(candidate_props["gridProperties"]["rowCount"]))
    if candidates[0][:6]!=["ID","Організація","ЄДРПОУ","Категорія","Сайт","Джерело"]:
        raise ValueError("Unexpected candidate headers")
    sources={email_key(r[3]):r[4] for row in crm[1:] if (r:=pad(row,5))[3] and r[4]}
    rows=[pad(r,10) for r in existing[1:]]
    known_names={key(r[0]) for r in rows if r[0]}
    known_emails={email_key(e) for r in rows for e in EMAIL.findall(r[2] or "")}
    blocked_emails=set()
    for title in ("Недійсні","Повернення"):
        source_tab=next((s["properties"] for s in meta["sheets"] if s["properties"]["title"]==title),None)
        if source_tab:
            for r in read(api,SID,title,"A1:A"+str(source_tab["gridProperties"]["rowCount"]))[1:]:
                if r:
                    blocked_emails.update(email_key(e) for e in EMAIL.findall(str(r[0])))
    known_hosts={host(r[9]) for r in rows if r[9]}
    categories_by_code={v:k for k,v in labels.items()}
    now=dt.datetime.now(ZoneInfo("Europe/Istanbul"))
    local_date=now.date()
    stamp=local_date.isoformat()
    event=os.environ.get("GITHUB_EVENT_NAME","")
    slot=collection_slot(now)
    if event in ("schedule","workflow_run") and slot is None:
        print("CONTACT_CATALOG_SKIP outside_business_window",stamp,flush=True)
        return
    state_props,state_data,history=load_state(api,meta)
    slot_key="SLOT:"+str(slot+1) if slot is not None else None
    if event in ("schedule","workflow_run") and history.get(slot_key,["","","","",""])[4]==stamp:
        print("CONTACT_CATALOG_SKIP already_completed_slot",stamp,slot+1,flush=True)
        return
    day=local_date.toordinal()*4+(slot if slot is not None else 3)
    state_changes={}
    run_id=os.environ.get("GITHUB_RUN_ID","manual")
    def remember(mode,site,profile,reason,days):
        k=state_key(mode,site)
        state_changes[k]=[k,(local_date+dt.timedelta(days=days)).isoformat(),labels.get(profile,""),reason,stamp,run_id]
    requests_out=[]
    def put(index,col,v,url):
        requests_out.append({"updateCells":{"start":{"sheetId":tab,"rowIndex":index,"columnIndex":col},"rows":[{"values":[cell(v,"Офіційне джерело: "+url+" | "+stamp)]}],"fields":"userEnteredValue,note"}})
    todo=[]
    for i,r in enumerate(rows,1):
        if (not all(r[:5]) or not r[9]) and not EXCLUDED.search(r[0]+" "+r[1]):
            site=r[9] or sources.get(email_key(r[2]),"")
            if site and site.startswith(("https://","http://")):
                todo.append((i,r[0],r[1],next(iter(EMAIL.findall(r[2] or "")),""),site,r))
    new=[]
    for row in candidates[1:]:
        r=pad(row,6)
        profile=canonical_profile(r[1],r[3],labels)
        if r[1] and profile and r[4] and key(r[1]) not in known_names and not EXCLUDED.search(r[1]+" "+r[3]+" "+r[4]):
            new.append((None,r[1],profile,"",r[4],[""]*10))
    seeds=[(None,name,categories_by_code[code],"",site,[""]*10) for name,code,site in SEEDS if code in categories_by_code]
    with requests.Session() as ref_session:
        ref_session.headers["User-Agent"]=UA
        refs,queried,refs_considered=reference_candidates(api,meta,ref_session,known_names,args.limit,labels,day)
        directory_leads=directory_candidates(ref_session,categories_by_code)
        independent_leads=independent_candidates(ref_session,day)
        eligible_independent={host(x[4]) for x in independent_leads if host(x[4]) not in known_hosts and key(x[1]) not in known_names and available_for_attempt(history,state_key("new",x[4]),stamp)}
        # The two timeout-prone APIs are optional fallback, never the sole new discovery path.
        general_leads=independent_leads
        if len(eligible_independent)<40:
            general_leads=general_leads+broad_candidates(ref_session,day)
    # New discovery has its own budget; it cannot be consumed by existing records.
    coverage=Counter(r[6] for r in rows if r[6])
    pool=directory_leads+seeds+rotate(refs,day)+rotate(new,day)+general_leads
    seen_names=set(known_names)
    seen_hosts=set(known_hosts)
    discovery=[]
    skipped_recent=0
    for item in pool:
        _,name,profile,_,site,_=item
        h=host(site)
        if not h or h in seen_hosts or key(name) in seen_names or not profile or EXCLUDED.search(name+" "+profile+" "+site):
            continue
        if not site.startswith(("https://","http://")):
            continue
        if not available_for_attempt(history,state_key("new",site),stamp):
            skipped_recent+=1
            continue
        seen_names.add(key(name));seen_hosts.add(h)
        discovery.append(item)
    todo=[x for x in rotate(todo,day) if available_for_attempt(history,state_key("enrich",x[4]),stamp)]
    todo.sort(key=lambda x:bool(x[5][3]))
    todo=todo[:args.enrich_limit]
    eligible_pool=len(discovery)
    discovery=select_for_research(discovery,args.limit,labels,day,coverage)
    # Parallelism across distinct organizations, each with its own session and per-site robots cache.
    work=discovery+todo
    appended=[]
    checked=0
    counts=Counter({"skipped_recent_candidates":skipped_recent})
    attempted_categories=Counter()
    broad_attempted=0
    broad_accepted=0
    accepted_categories=Counter()
    changed_rows=set()
    phones_added=0
    new_with_city=0
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        for item,result,fetched in executor.map(discover_one,work):
            i,name,profile,known,site,old=item
            checked+=int(fetched)
            if i is not None:
                remember("enrich",site,profile,"phone_found" if result.get("phone") else "no_phone",3 if result.get("phone") else 7)
                counts["enrich_accessed"]+=int(fetched)
                if known and not (email_key(result.get("email",("",""))[0])==email_key(known) or host(site)==known.split("@")[-1].lower().removeprefix("www.")):
                    counts["enrich_identity_unconfirmed"]+=1
                    continue
                if not old[9] and fetched:
                    put(i,9,site,site);changed_rows.add(i)
                for col,label in [(2,"email"),(3,"phone"),(4,"city")]:
                    if not old[col] and label in result:
                        value,url=result[label]
                        if col==2 and email_key(value) in known_emails|blocked_emails:
                            continue
                        put(i,col,value,url);changed_rows.add(i)
                        if col==3:
                            phones_added+=1
                        if col==2:
                            known_emails.add(email_key(value))
                continue
            if profile==GENERAL_PROFILE:
                broad_attempted+=1
            attempted_categories[labels.get(profile,"GENERAL")]+=1
            remember("new",site,profile,"unavailable" if not fetched else "missing_contact" if not eligible_new(result) else "reviewed",7 if not fetched else 21)
            counts["new_accessed"]+=int(fetched)
            if not fetched:
                counts["site_unavailable_or_disallowed"]+=1
                continue
            if not result.get("email"):
                counts["missing_org_email"]+=1
            if not result.get("phone"):
                counts["missing_org_phone"]+=1
            if not eligible_new(result):
                continue
            if email_key(result["email"][0]) in blocked_emails:
                counts["historical_bounce_email"]+=1
                continue
            proposed_profile=profile
            profile,classification=classify_candidate(name,profile,result,categories)
            if not profile and proposed_profile!=GENERAL_PROFILE and classification=="category_unconfirmed":
                profile,classification=classify_general(name,result,categories)
            if not profile:
                counts[classification]+=1
                continue
            counts["classification_"+classification]+=1
            if key(name) in known_names or email_key(result["email"][0]) in known_emails or host(site) in known_hosts:
                counts["duplicate"]+=1
                continue
            known_names.add(key(name));known_emails.add(email_key(result["email"][0]));known_hosts.add(host(site))
            if profile=="Потребує уточнення":
                description,desc_url=result.get("description",("",""))
                if not neutral_sentence(description):
                    description=f"Попередній профіль за джерелом — {proposed_profile.lower()}; спеціалізацію слід уточнити."
                    desc_url=result["evidence"][1]
                desc_method="Попередній опис; категорія не підтверджена"
            else:
                description,desc_url,desc_method=description_for(profile,result,category_by_label[profile])
            desc_note=desc_method+": "+desc_url+" | "+stamp
            city,city_url=result.get("city",("",""))
            new_with_city+=bool(city)
            code=labels.get(profile,"ZZ-00")
            accepted_categories[code]+=1
            if proposed_profile==GENERAL_PROFILE:
                broad_accepted+=1
            remember("new",site,proposed_profile,"added",365)
            appended.append({"values":[cell(name,"Офіційний сайт: "+site),cell(profile)]+[cell(result[k][0],"Офіційне джерело: "+result[k][1]+" | "+stamp) for k in ("email","phone")]+[cell(city,("Офіційне джерело: "+city_url+" | "+stamp) if city else "Місто не підтверджено; необов'язкове поле."),cell(code,("Потребує уточнення; попередня категорія: "+proposed_profile if code=="ZZ-00" else "Категорія за профілем офіційного сайту")+": "+result["evidence"][1]+" | "+stamp),cell(profile),cell(description,desc_note),cell("Не телефонували","Ручний статус; згода не встановлена."),cell(site,"Офіційний сайт, використаний для пошуку | "+stamp+(" | Джерело кандидата: "+old[9]+" (OpenStreetMap contributors, ODbL: https://www.openstreetmap.org/copyright)" if proposed_profile==GENERAL_PROFILE and "openstreetmap.org/" in old[9] else " | Джерело кандидата: "+old[9] if proposed_profile==GENERAL_PROFILE else ""))]})
    if appended:
        start=len(existing)
        end=start+len(appended)
        if end>props["gridProperties"]["rowCount"]:
            requests_out.insert(0,{"appendDimension":{"sheetId":tab,"dimension":"ROWS","length":max(100,len(appended))}})
        requests_out.append({"updateCells":{"start":{"sheetId":tab,"rowIndex":start,"columnIndex":0},"rows":appended,"fields":"userEnteredValue,note"}})
        requests_out.append({"setDataValidation":{"range":{"sheetId":tab,"startRowIndex":start,"endRowIndex":end,"startColumnIndex":8,"endColumnIndex":9},"rule":{"condition":{"type":"ONE_OF_LIST","values":[{"userEnteredValue":v} for v in ["Не визначено","Не телефонували","Не відповідають","Передзвонити","Згоду отримано","Пропозицію надіслано","Зацікавлені","Відмовилися","Співпрацюємо"]]},"strict":True,"showCustomUi":True}}})
        requests_out.append({"setBasicFilter":{"filter":{"range":{"sheetId":tab,"startRowIndex":0,"endRowIndex":end,"startColumnIndex":0,"endColumnIndex":10}}}})
    if len(existing)+len(appended)>1:
        requests_out.append({"sortRange":{"range":{"sheetId":tab,"startRowIndex":1,"endRowIndex":len(existing)+len(appended),"startColumnIndex":0,"endColumnIndex":10},"sortSpecs":[{"dimensionIndex":5,"sortOrder":"ASCENDING"},{"dimensionIndex":0,"sortOrder":"ASCENDING"}]}})
    updated_cells=sum("updateCells" in r for r in requests_out)-bool(appended)
    if slot_key:
        state_changes[slot_key]=[slot_key,"","","completed",stamp,run_id]
    requests_out.extend(state_requests(state_props,state_data,history,state_changes))
    if requests_out:
        # Resolve by stable ID again, so a tab rename never leaves a stale A1 title.
        current=api.get(spreadsheetId=SID,fields="sheets(properties)").execute()
        latest=next(s["properties"] for s in current["sheets"] if s["properties"]["sheetId"]==WORKING_SHEET_ID)
        working_title=latest["title"]
        if latest["gridProperties"]["rowCount"]!=props["gridProperties"]["rowCount"] or read(api,SID,working_title,"A1:J"+str(latest["gridProperties"]["rowCount"]))!=existing:
            raise RuntimeError("Contact table changed during research; retry next run")
        api.batchUpdate(spreadsheetId=SID,body={"requests":requests_out}).execute()
    final=read(api,SID,working_title,"A1:J"+str(max(props["gridProperties"]["rowCount"],len(existing)+len(appended))))
    if final[0]!=HEADER or len(final)<len(existing)+len(appended):
        raise RuntimeError("Readback failed")
    metrics={"slot":slot+1 if slot is not None else 0,"attempted":len(work),"sites_accessed":checked,"updated_cells":updated_cells,"new_added":len(appended),"new_complete":new_with_city,"total_rows":len(final)-1,"complete":sum(all(pad(r,5)[:5]) for r in final[1:]),"new_attempted":len(discovery),"enrich_attempted":len(todo),"enriched_records":len(changed_rows),"existing_phones_added":phones_added,"new_phones_added":len(appended),"candidate_pool":len(pool),"broad_leads":len(general_leads),"independent_leads":len(independent_leads),"independent_eligible":len(eligible_independent),"broad_attempted":broad_attempted,"broad_accepted":broad_accepted,"directory_leads":len(directory_leads),"eligible_pool":eligible_pool,"seed_leads":len(seeds),"discovery_categories_queried":queried,"reference_entities_considered":refs_considered}
    print("CONTACT_CATALOG",*(str(k)+" "+str(v) for k,v in metrics.items()),flush=True)
    print("CONTACT_CATALOG_REASONS",json.dumps(dict(counts),ensure_ascii=False,sort_keys=True),flush=True)
    print("CONTACT_CATALOG_CATEGORIES",json.dumps(dict(accepted_categories),sort_keys=True),flush=True)
    print("CONTACT_CATALOG_ATTEMPTED_CATEGORIES",json.dumps(dict(attempted_categories),sort_keys=True),flush=True)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a",encoding="utf-8") as summary:
            summary.write("## Contact catalog\n\n| Metric | Count |\n|---|---:|\n")
            for k,v in metrics.items():
                summary.write(f"| {k} | {v} |\n")
            summary.write("\nRejection / access counts (may overlap): "+json.dumps(dict(counts),sort_keys=True)+"\n\nNew records by category: "+json.dumps(dict(accepted_categories),sort_keys=True)+"\n")
if __name__=="__main__":
    main()

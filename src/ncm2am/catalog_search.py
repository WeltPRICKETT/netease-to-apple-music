"""Multi-storefront Apple Music catalog search, 3-tier version scorer, and anti-homonym guard."""

from __future__ import annotations

import base64
import concurrent.futures
import difflib
import json
import os
import random
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .matching import atomic_write_json, utc_now_iso

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

REJECT_KEYWORDS = (
    "伴奏",
    "karaoke",
    "カラオケ",
    "歌っちゃ王",
    "原曲歌手",
    "ringtone",
    "8-bit",
    "lullaby",
    "in the style of",
    "originally performed by",
    "tribute to",
    "卡拉ok",
    "铃声",
)

LIVE_REMIX_PATTERNS = (
    r"\blive\b",
    r"\bconcert\b",
    r"\bunplugged\b",
    r"\bacoustic\b",
    r"\bremix\b",
    r"\brework\b",
    r"\bdemo\b",
    r"\bradio edit\b",
    r"\bclub mix\b",
    r"\bmix\b",
    r"\bdj\b",
    r"\bfirst take\b",
    r"\bsession\b",
    r"\b\d(?:\.\d)?x\b",
    r"加速版",
    r"变速版",
    r"现场",
    r"演唱会",
    r"不插电",
    r"清唱",
    r"dj版",
    r"dj阿",
)

INSTRUMENTAL_PATTERNS = (
    r"\binstrumental\b",
    r"\boff vocal\b",
    r"\binst\.?\b",
    r"\bpiano ver",
    r"\bmusic box\b",
    r"纯音乐",
    r"钢琴版",
    r"八音盒",
    r"伴奏",
)

COVER_PATTERNS = (
    r"\bcover\b",
    r"\btribute\b",
    r"翻唱",
)

GENERIC_ARTISTS = {"various artists", "群星", "unknown", "unknown artist", "va", ""}

# Common bilingual/localized artist equivalences observed across NetEase and Apple Music storefronts.
ARTIST_ALIASES: list[set[str]] = [
    {"utada", "hikaru utada", "宇多田光", "宇多田ヒカル"},
    {"jay chou", "周杰伦", "周杰倫"},
    {"eason chan", "陈奕迅", "陳奕迅", "eason"},
    {"faye wong", "王菲", "shirley wong"},
    {"leslie cheung", "张国荣", "張國榮"},
    {"anita mui", "梅艳芳", "梅艷芳"},
    {"priscilla chan", "陈慧娴", "陳慧嫻"},
    {"sally yeh", "叶蒨文", "葉蒨文", "叶倩文"},
    {"teresa teng", "邓丽君", "鄧麗君"},
    {"jacky cheung", "张学友", "張學友"},
    {"andy lau", "刘德华", "劉德華"},
    {"leon lai", "黎明"},
    {"aaron kwok", "郭富城"},
    {"joey yung", "容祖儿", "容祖兒"},
    {"david tao", "陶喆"},
    {"jj lin", "林俊杰", "林俊傑"},
    {"mayday", "五月天"},
    {"sodagreen", "苏打绿", "蘇打綠"},
    {"joe hisaishi", "久石让", "久石譲"},
    {"yuki kajiura", "梶浦由记", "梶浦由記"},
    {"hiroyuki sawano", "泽野弘之", "澤野弘之"},
    {"ryuichi sakamoto", "坂本龙一", "坂本龍一"},
    {"kenshi yonezu", "米津玄师", "米津玄師", "hachi"},
    {"aimyon", "あいみょん", "爱缪"},
    {"yorushika", "ヨルシカ", "夜鹿"},
    {"yoasobi"},
    {"radwimps"},
    {"zard", "坂井泉水"},
    {"hatsune miku", "初音ミク", "初音未来"},
    {"seiko matsuda", "松田圣子", "松田聖子"},
    {"miyuki nakajima", "中岛美雪", "中島みゆき"},
    {"akina nakamori", "中森明菜"},
    {"akira kosemura", "小瀬村晶", "小濑村晶"},
    {"hideyuki fukasawa", "深澤秀行", "深泽秀行"},
    {"satoru kosaki", "神前暁", "神前晓"},
    {"yu takami", "髙見優", "高见优"},
    {"kan sawada", "沢田完", "泽田完"},
    {"manabu miwa", "三輪学", "三轮学"},
    {"hitomi kuroishi", "黒石ひとみ", "黑石瞳"},
    {"fuminori matsumoto", "松本文紀", "松本文纪"},
    {"aina the end", "アイナジエンド", "アイナ・ジ・エンド"},
    {"sangatsu no phantasia", "三月のパンタシア"},
    {"hoyo-mix", "hoyomix", "陈致逸", "yu-peng chen", "陈致逸 / hoyo-mix"},
    {"london symphony orchestra", "伦敦交响乐团", "倫敦交響樂團"},
    {"berliner philharmoniker", "berlin philharmonic", "柏林爱乐乐团", "柏林愛樂樂團"},
    {"wiener philharmoniker", "vienna philharmonic", "维也纳爱乐乐团", "維也納愛樂樂團"},
    {"herbert von karajan", "卡拉扬", "赫伯特冯卡拉扬", "赫伯特·冯·卡拉扬"},
    {"seiji ozawa", "小泽征尔", "小澤征爾"},
    {"claudio abbado", "阿巴多", "克劳迪奥·阿巴多"},
    {"gabriel faure", "faure", "fauré", "福雷", "加布里埃尔·福雷"},
    {"claude debussy", "debussy", "德彪西"},
    {"maurice ravel", "ravel", "拉威尔"},
    {"frederic chopin", "chopin", "肖邦"},
    {"wolfgang amadeus mozart", "mozart", "莫扎特"},
    {"ludwig van beethoven", "beethoven", "贝多芬"},
    {"johann sebastian bach", "bach", "巴赫"},
    {"antonio vivaldi", "vivaldi", "维瓦尔第"},
    {"pyotr ilyich tchaikovsky", "tchaikovsky", "柴可夫斯基"},
    {"sergei rachmaninoff", "rachmaninoff", "拉赫玛尼诺夫"},
    {"franz schubert", "schubert", "舒伯特"},
    {"franz liszt", "liszt", "李斯特"},
    {"camille saint-saens", "saint-saens", "saint-saëns", "圣桑"},
    {"erik satie", "satie", "萨蒂"},
    {"max richter", "马克斯·里希特", "马克思・李希特", "马克思李希特"},
    {"andrea bocelli", "安德烈·波切利"},
    {"secret garden", "神秘园"},
    {"lindsey stirling", "林赛·斯特林"},
    {"iu", "李知恩"},
    {"g-dragon", "权志龙"},
    {"wu bai", "伍佰"},
    {"wanting qu", "曲婉婷"},
    {"angela chang", "张韶涵"},
    {"cyndi wang", "王心凌"},
    {"stefanie sun", "孙燕姿"},
    {"fish leong", "梁静茹"},
    {"joanna wang", "王若琳"},
    {"hebe tien", "田馥甄"},
    {"yoga lin", "林宥嘉"},
    {"khalil fong", "方大同"},
    {"lala hsu", "徐佳莹"},
    {"cheer chen", "陈绮贞"},
    {"deserts xuan", "张悬"},
    {"wakin chau", "周华健"},
    {"jonathan lee", "李宗盛"},
    {"chyi yu", "齐豫"},
    {"tsai chin", "蔡琴"},
    {"fei yu-ching", "费玉清"},
    {"sarah brightman", "莎拉・布莱曼", "莎拉布莱曼"},
    {"glenn gould", "格伦・古尔德", "格伦古尔德"},
    {"gidon kremer", "吉顿・克莱默", "吉顿克莱默"},
    {"jascha heifetz", "亚莎・海菲兹", "亚莎海菲兹"},
    {"go sakabe", "坂部剛", "坂部刚"},
    {"kessoku band", "結束バンド"},
    {"kaf", "花譜"},
]

_T2S_PAIRS = [
    ("陳", "陈"), ("張", "张"), ("黃", "黄"), ("楊", "杨"), ("劉", "刘"), ("吳", "吴"),
    ("鄭", "郑"), ("馮", "冯"), ("衛", "卫"), ("蔣", "蒋"), ("韓", "韩"), ("許", "许"),
    ("呂", "吕"), ("嚴", "严"), ("華", "华"), ("葉", "叶"), ("蒨", "倩"), ("國", "国"),
    ("榮", "荣"), ("豔", "艳"), ("嫻", "娴"), ("學", "学"), ("傑", "杰"), ("倫", "伦"),
    ("澤", "泽"), ("讓", "让"), ("記", "记"), ("龍", "龙"), ("愛", "爱"), ("聽", "听"),
    ("風", "风"), ("雲", "云"), ("夢", "梦"), ("書", "书"), ("畫", "画"), ("語", "语"),
    ("說", "说"), ("詞", "词"), ("聲", "声"), ("響", "响"), ("樂", "乐"), ("韻", "韵"),
    ("燈", "灯"), ("歲", "岁"), ("時", "时"), ("戀", "恋"), ("緣", "缘"), ("憶", "忆"),
    ("卻", "却"), ("離", "离"), ("別", "别"), ("歸", "归"), ("來", "来"), ("飛", "飞"),
    ("飄", "飘"), ("蕩", "荡"), ("遠", "远"), ("溫", "温"), ("獨", "独"), ("傷", "伤"),
    ("淚", "泪"), ("經", "经"), ("現", "现"), ("開", "开"), ("結", "结"), ("繼", "继"),
    ("續", "续"), ("變", "变"), ("選", "选"), ("擇", "择"), ("決", "决"), ("間", "间"),
    ("紅", "红"), ("藍", "蓝"), ("綠", "绿"), ("銀", "银"), ("鐵", "铁"), ("銅", "铜"),
    ("紙", "纸"), ("筆", "笔"), ("詩", "诗"), ("電", "电"), ("氣", "气"), ("長", "长"),
    ("輕", "轻"), ("舊", "旧"), ("壞", "坏"), ("錯", "错"), ("惡", "恶"), ("醜", "丑"),
    ("難", "难"), ("簡", "简"), ("繁", "繁"), ("關", "关"), ("進", "进"), ("東", "东"),
    ("為", "为"), ("與", "与"), ("無", "无"), ("這", "这"), ("個", "个"), ("們", "们"),
    ("誰", "谁"), ("麼", "么"), ("裡", "里"), ("後", "后"), ("點", "点"), ("線", "线"),
    ("邊", "边"), ("雙", "双"), ("對", "对"), ("過", "过"), ("還", "还"), ("會", "会"),
    ("給", "给"), ("從", "从"), ("實", "实"), ("體", "体"), ("寫", "写"), ("讀", "读"),
    ("見", "见"), ("親", "亲"), ("問", "问"), ("請", "请"), ("認", "认"), ("識", "识"),
    ("謝", "谢"), ("話", "话"), ("該", "该"), ("試", "试"), ("廣", "广"), ("廠", "厂"),
    ("應", "应"), ("當", "当"), ("發", "发"), ("頭", "头"), ("題", "题"), ("顏", "颜"),
    ("類", "类"), ("願", "愿"), ("馬", "马"), ("鳥", "鸟"), ("魚", "鱼"), ("鳳", "凤"),
    ("鳴", "鸣"), ("麥", "麦"), ("齊", "齐"), ("齒", "齿"), ("齡", "龄"), ("萬", "万"),
    ("億", "亿"), ("兩", "两"), ("幾", "几"), ("號", "号"), ("隻", "只"), ("臺", "台"),
    ("灣", "湾"), ("亞", "亚"), ("歐", "欧"), ("陽", "阳"), ("陰", "阴"), ("陸", "陆"),
    ("際", "际"), ("隨", "随"), ("隱", "隐"), ("靈", "灵"), ("靜", "静"), ("韋", "韦"),
    ("頂", "顶"), ("項", "项"), ("順", "顺"), ("須", "须"), ("預", "预"), ("領", "领"),
    ("顆", "颗"), ("額", "额"), ("飲", "饮"), ("飯", "饭"), ("館", "馆"), ("餘", "余"),
    ("驗", "验"), ("驚", "惊"), ("鬆", "松"), ("髮", "发"), ("鬧", "闹"), ("鮮", "鲜"),
    ("麗", "丽"), ("黨", "党"), ("聖", "圣"), ("純", "纯"), ("遲", "迟"), ("遺", "遗"),
    ("鄰", "邻"), ("鬱", "郁"), ("鐘", "钟"), ("鎮", "镇"), ("鏡", "镜"), ("門", "门"),
    ("閃", "闪"), ("閉", "闭"), ("聞", "闻"), ("閣", "阁"), ("閱", "阅"), ("隊", "队"),
    ("階", "阶"), ("險", "险"), ("雜", "杂"), ("雖", "虽"), ("霧", "雾"), ("專", "专"),
    ("業", "业"), ("絲", "丝"), ("丟", "丢"), ("並", "并"), ("臨", "临"), ("舉", "举"),
    ("義", "义"), ("習", "习"), ("鄉", "乡"), ("買", "买"), ("亂", "乱"), ("爭", "争"),
    ("於", "于"), ("產", "产"), ("僅", "仅"), ("價", "价"), ("優", "优"), ("傳", "传"),
    ("偽", "伪"), ("兒", "儿"), ("內", "内"), ("軍", "军"), ("農", "农"), ("衝", "冲"),
    ("準", "准"), ("減", "减"), ("創", "创"), ("劇", "剧"), ("劍", "剑"), ("動", "动"),
    ("務", "务"), ("勝", "胜"), ("勞", "劳"), ("勢", "势"), ("區", "区"), ("醫", "医"),
    ("協", "协"), ("單", "单"), ("賣", "卖"), ("歷", "历"), ("壓", "压"), ("厭", "厌"),
    ("厲", "厉"), ("參", "参"), ("嘆", "叹"), ("啟", "启"), ("週", "周"), ("喚", "唤"),
    ("團", "团"), ("園", "园"), ("圍", "围"), ("圓", "圆"), ("圖", "图"), ("場", "场"),
    ("塊", "块"), ("堅", "坚"), ("報", "报"), ("塵", "尘"), ("處", "处"), ("備", "备"),
    ("復", "复"), ("夠", "够"), ("奪", "夺"), ("奮", "奋"), ("獎", "奖"), ("奧", "奥"),
    ("媽", "妈"), ("婦", "妇"), ("嬰", "婴"), ("孫", "孙"), ("寧", "宁"), ("審", "审"),
    ("寬", "宽"), ("寵", "宠"), ("寶", "宝"), ("將", "将"), ("尋", "寻"), ("導", "导"),
    ("層", "层"), ("屬", "属"), ("島", "岛"), ("嶺", "岭"), ("幣", "币"), ("師", "师"),
    ("幫", "帮"), ("幹", "干"), ("慶", "庆"), ("異", "异"), ("棄", "弃"), ("強", "强"),
    ("彈", "弹"), ("錄", "录"), ("彙", "汇"), ("徑", "径"), ("徵", "征"), ("徹", "彻"),
    ("態", "态"), ("懷", "怀"), ("懸", "悬"), ("總", "总"), ("恆", "恒"), ("惱", "恼"),
    ("慘", "惨"), ("慣", "惯"), ("憐", "怜"), ("憑", "凭"), ("憲", "宪"), ("憂", "忧"),
    ("戰", "战"), ("戲", "戏"), ("戶", "户"), ("擴", "扩"), ("掃", "扫"), ("揚", "扬"),
    ("換", "换"), ("揮", "挥"), ("損", "损"), ("搖", "摇"), ("攜", "携"), ("攝", "摄"),
    ("擺", "摆"), ("敵", "敌"), ("數", "数"), ("斷", "断"), ("條", "条"), ("極", "极"),
    ("標", "标"), ("樣", "样"), ("樹", "树"), ("橋", "桥"), ("機", "机"), ("權", "权"),
    ("歡", "欢"), ("殘", "残"), ("殺", "杀"), ("畢", "毕"), ("漢", "汉"), ("湯", "汤"),
    ("滿", "满"), ("漸", "渐"), ("潔", "洁"), ("潛", "潜"), ("濟", "济"), ("濤", "涛"),
    ("濱", "滨"), ("燒", "烧"), ("營", "营"), ("燦", "灿"), ("爛", "烂"), ("爺", "爷"),
    ("獲", "获"), ("獻", "献"), ("環", "环"), ("盤", "盘"), ("盡", "尽"), ("監", "监"),
    ("蓋", "盖"), ("眾", "众"), ("睜", "睁"), ("禮", "礼"), ("種", "种"), ("稱", "称"),
    ("積", "积"), ("穩", "稳"), ("競", "竞"), ("節", "节"), ("範", "范"), ("築", "筑"),
    ("糧", "粮"), ("約", "约"), ("級", "级"), ("紀", "纪"), ("紛", "纷"), ("細", "细"),
    ("終", "终"), ("組", "组"), ("絕", "绝"), ("統", "统"), ("維", "维"), ("網", "网"),
    ("練", "练"), ("績", "绩"), ("織", "织"), ("繞", "绕"), ("繪", "绘"), ("羅", "罗"),
    ("聯", "联"), ("聰", "聪"), ("職", "职"), ("肅", "肃"), ("腦", "脑"), ("臉", "脸"),
    ("興", "兴"), ("艦", "舰"), ("蘇", "苏"), ("藝", "艺"), ("藥", "药"), ("虧", "亏"),
    ("蟲", "虫"), ("補", "补"), ("裝", "装"), ("製", "制"), ("複", "复"), ("觀", "观"),
    ("規", "规"), ("視", "视"), ("覺", "觉"), ("覽", "览"), ("觸", "触"), ("訂", "订"),
    ("計", "计"), ("討", "讨"), ("訊", "讯"), ("設", "设"), ("訴", "诉"), ("譯", "译"),
    ("詳", "详"), ("誤", "误"), ("課", "课"), ("調", "调"), ("談", "谈"), ("論", "论"),
    ("諸", "诸"), ("諾", "诺"), ("讚", "赞"), ("貝", "贝"), ("貞", "贞"), ("負", "负"),
    ("財", "财"), ("貧", "贫"), ("貨", "货"), ("責", "责"), ("貴", "贵"), ("費", "费"),
    ("資", "资"), ("質", "质"), ("賽", "赛"), ("贊", "赞"), ("贏", "赢"), ("趙", "赵"),
    ("趕", "赶"), ("趣", "趣"), ("跡", "迹"), ("躍", "跃"), ("車", "车"), ("軌", "轨"),
    ("軒", "轩"), ("軟", "软"), ("載", "载"), ("輪", "轮"), ("輸", "输"), ("轉", "转"),
    ("辦", "办"), ("辭", "辞"), ("違", "违"), ("連", "连"), ("運", "运"), ("達", "达"),
    ("邏", "逻"), ("郵", "邮"), ("釋", "释"), ("針", "针"), ("釣", "钓"), ("銘", "铭"),
    ("錢", "钱"), ("鋼", "钢"), ("錦", "锦"), ("頻", "频"), ("顛", "颠"), ("顧", "顾"),
    ("顯", "显"), ("駿", "骏"),
]
T2S_MAP = str.maketrans({t: s for t, s in _T2S_PAIRS if len(t) == 1 and len(s) == 1})


def normalize_storefront(storefront: str) -> str:
    sf = re.sub(r"[^a-z]", "", (storefront or "cn").strip().lower())
    if len(sf) != 2:
        raise ValueError(f"Invalid Apple Music storefront code {storefront!r}; expected 2-letter ISO code (e.g. cn, us, jp, hk, tw, gb)")
    return sf


def to_simplified(text: str) -> str:
    return text.translate(T2S_MAP)


def strip_subtitle(title: str) -> str:
    """Strip trailing parentheticals, brackets, and spaced dash subtitles."""
    s = unicodedata.normalize("NFKC", title).strip()
    for left, right in (("「", "」"), ("『", "』"), ('"', '"')):
        if s.startswith(left) and s.endswith(right) and len(s) > 2:
            s = s[1:-1].strip()
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"\s*[\(\[（【《][^()\[\]（）【】《》]*[\)\]）】》]\s*(?:EP|Single|OST)?\s*$", "", s, flags=re.IGNORECASE).strip()
        s = re.sub(r"\s*[~～][^~～]{2,40}[~～]\s*$", "", s).strip()
        s = re.sub(r"\s+[-—~～]\s+.+$", "", s).strip()
        s = re.sub(r"\s+(?:arrange\s+ver\.?|acoustic\s+ver\.?|ep|single)$", "", s, flags=re.IGNORECASE).strip()
    return s if s else unicodedata.normalize("NFKC", title).strip()


def normalize_text(text: str) -> str:
    """NFKC, simplified Chinese fold, lowercase, strip punctuation, collapse whitespace."""
    s = to_simplified(unicodedata.normalize("NFKC", text)).lower().strip()
    s = re.sub(r"[&＆、/,·•・\-—_~～:：;；!！?？.'\"`“”‘’「」『』《》【】\[\]()（）]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def compact_text(text: str) -> str:
    return re.sub(r"\s+", "", normalize_text(text))


def detect_script_family(text: str) -> set[str]:
    families: set[str] = set()
    for ch in text:
        cp = ord(ch)
        if 0x3040 <= cp <= 0x30FF or 0x31F0 <= cp <= 0x31FF:
            families.add("jp_kana")
        elif 0xAC00 <= cp <= 0xD7AF or 0x1100 <= cp <= 0x11FF:
            families.add("ko")
        elif 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF:
            families.add("cjk")
        elif ("a" <= ch.lower() <= "z") or (0x00C0 <= cp <= 0x024F):
            families.add("latin")
    return families


def has_any_pattern(text: str, patterns: tuple[str, ...]) -> bool:
    low = unicodedata.normalize("NFKC", text).lower()
    return any(re.search(pat, low) for pat in patterns)


def extract_album_id(url: str) -> str:
    m = re.search(r"/album/(?:[^/]+/)?(\d+)", url or "")
    return m.group(1) if m else ""


def is_title_like_alias(alias: str) -> bool:
    s = alias.strip()
    if not s or len(s) > 65:
        return False
    noise_markers = (
        "主题曲", "片头曲", "片尾曲", "插曲", "宣传曲", "推广曲", "印象曲",
        "原声", "tv动画", "tvアニメ", "动画电影", "电影《", "日剧《", "游戏《",
        "原唱:", "原唱：", "ed1", "ed2", "op1", "op2", "テーマ",
    )
    low = s.lower()
    return not any(m in low for m in noise_markers)


def is_low_distinctiveness_title(title: str) -> bool:
    stripped = strip_subtitle(title)
    norm = normalize_text(stripped)
    comp = compact_text(stripped)
    tokens = [t for t in norm.split() if t]
    ascii_only = re.sub(r"[^a-z0-9]", "", comp)
    cjk_only = [c for c in comp if ord(c) >= 0x3040]
    kana_only = [c for c in comp if 0x30A0 <= ord(c) <= 0x30FF]

    if ascii_only and not cjk_only:
        if len(tokens) <= 1 or len(ascii_only) <= 6:
            return True
        if len(tokens) == 2 and len(ascii_only) <= 16:
            return True
    if cjk_only and not ascii_only:
        if len(cjk_only) <= 4:
            return True
        if len(kana_only) == len(cjk_only) and len(kana_only) <= 6:
            return True
    if len(tokens) <= 1 and len(comp) <= 6:
        return True
    generic_phrases = {
        "home", "stay", "time", "meaning", "lost", "rain", "blue", "love",
        "memory", "memories", "forever", "alone", "hello", "goodbye", "dream",
        "dreams", "smile", "hope", "star", "stars", "night", "morning", "tomorrow",
        "demain", "merci", "pardon", "bonjour", "encore", "destiny", "happiness",
        "finale", "moi je", "love you so", "feel the rain", "city of angels",
        "revolving door", "endless dreams", "no more goodbyes", "i am not alone",
        "song of the forest", "brand new world",
    }
    return norm in generic_phrases


_ALIAS_LOOKUP: dict[str, set[int]] = {}
for _idx, _grp in enumerate(ARTIST_ALIASES):
    for _name in _grp:
        _key = normalize_text(_name)
        if _key:
            _ALIAS_LOOKUP.setdefault(_key, set()).add(_idx)
        _ckey = compact_text(_name)
        if _ckey:
            _ALIAS_LOOKUP.setdefault(_ckey, set()).add(_idx)


def split_artists(artist_str: str) -> list[str]:
    parts = re.split(r"\s*(?:&|＆|,|、|/|\bfeat\.?\b|\bft\.?\b|\bwith\b)\s*", artist_str, flags=re.IGNORECASE)
    out = [p.strip() for p in parts if p.strip()]
    if artist_str.strip() and artist_str.strip() not in out:
        out.insert(0, artist_str.strip())
    return out


def artist_similarity(ne_artists: list[str], ap_artist: str, ap_album_artist: str = "", ap_composer: str = "") -> tuple[bool, float, str]:
    valid_ne = [a for a in ne_artists if normalize_text(a) not in GENERIC_ARTISTS]
    if not valid_ne:
        return False, 0.0, "generic_or_empty_netease_artist"

    ap_parts = split_artists(ap_artist)
    if ap_album_artist and ap_album_artist != ap_artist:
        ap_parts.extend(split_artists(ap_album_artist))

    ne_norms = [(a, normalize_text(a), compact_text(a)) for a in valid_ne]
    ap_norms = [(a, normalize_text(a), compact_text(a)) for a in ap_parts if normalize_text(a)]

    for _, n_norm, n_comp in ne_norms:
        for _, a_norm, a_comp in ap_norms:
            if n_norm and a_norm and (n_norm == a_norm or n_comp == a_comp):
                return True, 1.0, "exact_artist"

    for _, n_norm, n_comp in ne_norms:
        n_groups = _ALIAS_LOOKUP.get(n_norm, set()) | _ALIAS_LOOKUP.get(n_comp, set())
        if not n_groups:
            continue
        for _, a_norm, a_comp in ap_norms:
            a_groups = _ALIAS_LOOKUP.get(a_norm, set()) | _ALIAS_LOOKUP.get(a_comp, set())
            if n_groups & a_groups:
                return True, 0.96, "alias_group_artist"

    best_overlap = 0.0
    for _, n_norm, n_comp in ne_norms:
        n_toks = set(n_norm.split())
        for _, a_norm, a_comp in ap_norms:
            if len(n_comp) >= 3 and len(a_comp) >= 3 and (n_comp in a_comp or a_comp in n_comp):
                if min(len(n_comp), len(a_comp)) >= 4 or (n_toks & set(a_norm.split())):
                    best_overlap = max(best_overlap, 0.9)
            a_toks = set(a_norm.split())
            if n_toks and a_toks:
                inter = n_toks & a_toks
                if inter:
                    jaccard = len(inter) / max(len(n_toks), len(a_toks))
                    recall = len(inter) / min(len(n_toks), len(a_toks))
                    if recall >= 0.5 and (len("".join(inter)) >= 4 or jaccard >= 0.5):
                        best_overlap = max(best_overlap, 0.78 + 0.15 * jaccard)

    if best_overlap >= 0.80:
        return True, best_overlap, "token_or_substring_artist"

    for _, n_norm, _ in ne_norms:
        for _, a_norm, _ in ap_norms:
            if len(n_norm) >= 4 and len(a_norm) >= 4:
                ratio = difflib.SequenceMatcher(None, n_norm, a_norm).ratio()
                if ratio >= 0.86:
                    return True, ratio, "fuzzy_artist"

    if ap_composer:
        comp_norm = normalize_text(ap_composer)
        for _, n_norm, n_comp in ne_norms:
            if len(n_comp) >= 4 and (n_comp in comp_norm or comp_norm in n_comp):
                return False, 0.45, "composer_only_match"

    return False, 0.0, "no_artist_match"


def compute_title_similarity(ne_track: dict[str, Any], ap_title: str) -> tuple[float, bool, str]:
    ne_title = ne_track["title"]
    ne_stripped = strip_subtitle(ne_title)
    ap_stripped = strip_subtitle(ap_title)

    ne_variants: list[tuple[str, str]] = [("title", ne_title), ("stripped", ne_stripped)]
    bilingual_split = re.match(r"^([\u3040-\u9fff\uac00-\ud7af\s·，,]+?)\s+([A-Za-zÀ-ÿ0-9'’\-\s]{4,})$", ne_stripped)
    if bilingual_split:
        ne_variants.append(("bilingual_cjk", bilingual_split.group(1).strip()))
        ne_variants.append(("bilingual_latin", bilingual_split.group(2).strip()))

    for tns in ne_track.get("trans_names") or []:
        if tns.strip():
            ne_variants.append(("trans_name", tns.strip()))
            ne_variants.append(("trans_stripped", strip_subtitle(tns.strip())))
    for alia in ne_track.get("aliases") or []:
        if is_title_like_alias(alia):
            ne_variants.append(("alias", alia.strip()))
            ne_variants.append(("alias_stripped", strip_subtitle(alia.strip())))

    ap_variants = [("ap_title", ap_title), ("ap_stripped", ap_stripped)]

    best_sim = 0.0
    exact_core = False
    best_kind = "none"

    for n_kind, n_val in ne_variants:
        n_norm = normalize_text(n_val)
        n_comp = compact_text(n_val)
        if not n_comp:
            continue
        for a_kind, a_val in ap_variants:
            a_norm = normalize_text(a_val)
            a_comp = compact_text(a_val)
            if not a_comp:
                continue
            if n_norm == a_norm or n_comp == a_comp:
                sim = 1.0 if (n_kind == "title" and a_kind == "ap_title") else 0.97
                exact_core = True
                if sim > best_sim:
                    best_sim = sim
                    best_kind = f"{n_kind}=={a_kind}"
            else:
                ratio = difflib.SequenceMatcher(None, n_norm, a_norm).ratio()
                if ratio > best_sim:
                    best_sim = ratio
                    best_kind = f"{n_kind}~={a_kind}"
                if n_kind.startswith("bilingual_") and len(n_comp) >= 5 and n_comp in a_comp:
                    seg_sim = 0.93
                    exact_core = True
                    if seg_sim > best_sim:
                        best_sim = seg_sim
                        best_kind = f"{n_kind}_in_{a_kind}"

    return best_sim, exact_core, best_kind


class AppleTokenManager:
    """Thread-safe dynamic JWT fetcher & 401 refresher for Apple Music Web Player."""

    def __init__(self, storefront: str = "cn") -> None:
        self.storefront = normalize_storefront(storefront)
        self._lock = threading.Lock()
        self._token: str = ""
        self._version: int = 0

    def _fetch_new_token(self) -> str:
        browse_url = f"https://music.apple.com/{self.storefront}/browse"
        req = urllib.request.Request(browse_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=20) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        m = re.search(r"/assets/index[^\"']+\.js", html)
        if not m:
            raise RuntimeError(f"Could not find /assets/index*.js bundle in {browse_url}")
        js_url = "https://music.apple.com" + m.group(0)
        js_req = urllib.request.Request(js_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(js_req, timeout=30) as resp:
            js = resp.read().decode("utf-8", errors="ignore")
        jwts = re.findall(r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}", js)
        if not jwts:
            raise RuntimeError(f"No JWT found in {js_url}")
        for tok in jwts:
            try:
                payload_b64 = tok.split(".")[1]
                pad = "=" * (-len(payload_b64) % 4)
                pl = json.loads(base64.urlsafe_b64decode(payload_b64 + pad))
                if pl.get("iss") == "AMPWebPlay":
                    return tok
            except Exception:
                continue
        return jwts[0]

    def get_token(self) -> tuple[str, int]:
        with self._lock:
            if not self._token:
                self._token = self._fetch_new_token()
                self._version += 1
            return self._token, self._version

    def refresh_if_needed(self, seen_version: int) -> tuple[str, int]:
        with self._lock:
            if self._version == seen_version or not self._token:
                self._token = self._fetch_new_token()
                self._version += 1
            return self._token, self._version


class SearchCacheClient:
    """Thread-safe crash-safe JSONL cache + Web SSR search + amp-api search/hydrator."""

    def __init__(
        self,
        cache_path: Path,
        token_mgr: AppleTokenManager,
        *,
        storefront: str = "cn",
        min_interval_s: float = 0.15,
    ) -> None:
        self.storefront = normalize_storefront(storefront)
        self.cache_path = cache_path
        self.token_mgr = token_mgr
        self.base_min_interval_s = min_interval_s
        self.min_interval_s = min_interval_s
        self._cache_lock = threading.Lock()
        self._rate_lock = threading.Lock()
        self._next_allowed_time = 0.0
        self._cooldown_until = 0.0
        self._consecutive_429 = 0
        self._consecutive_200 = 0
        self._last_429_log = 0.0
        self._cache: dict[str, list[dict[str, Any]]] = {}
        self._ssr_cache: dict[str, list[str]] = {}
        self._hydrated_songs: dict[str, dict[str, Any]] = {}
        self._load_cache()

    def _cache_key(self, term: str) -> str:
        return f"{self.storefront}::{term}"

    def _load_cache(self) -> None:
        if not self.cache_path.exists():
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            return
        with open(self.cache_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                rec_sf = str(rec.get("storefront") or "cn").lower()
                if rec_sf != self.storefront:
                    continue
                kind = rec.get("kind")
                if kind == "ssr_ids":
                    term = rec.get("term")
                    sids = rec.get("song_ids")
                    if isinstance(term, str) and isinstance(sids, list):
                        self._ssr_cache[term] = [str(x) for x in sids]
                elif kind == "hydrated_batch":
                    songs_map = rec.get("songs")
                    if isinstance(songs_map, dict):
                        for sid, sobj in songs_map.items():
                            self._hydrated_songs[str(sid)] = sobj
                else:
                    term = rec.get("term")
                    songs = rec.get("songs")
                    if isinstance(term, str) and isinstance(songs, list):
                        self._cache[term] = songs
                        for sobj in songs:
                            if isinstance(sobj, dict) and sobj.get("id"):
                                self._hydrated_songs[str(sobj["id"])] = sobj

    def _pace(self) -> None:
        while True:
            with self._rate_lock:
                now = time.monotonic()
                gate = max(self._next_allowed_time, self._cooldown_until)
                if now >= gate:
                    self._next_allowed_time = now + self.min_interval_s
                    return
                wait = gate - now
            time.sleep(min(wait, 5.0))

    def _on_success(self) -> None:
        with self._rate_lock:
            self._consecutive_429 = 0
            self._consecutive_200 += 1
            if self._consecutive_200 >= 40 and self.min_interval_s > self.base_min_interval_s:
                self.min_interval_s = max(self.base_min_interval_s, self.min_interval_s * 0.9)
                self._consecutive_200 = 0

    def _on_rate_limit(self, retry_after_header: str | None = None) -> float:
        with self._rate_lock:
            now = time.monotonic()
            if now < self._cooldown_until - 1.0:
                return self._cooldown_until - now
            self._consecutive_200 = 0
            self._consecutive_429 += 1
            if retry_after_header and retry_after_header.isdigit():
                cooldown = max(5.0, float(retry_after_header))
            else:
                cooldown = min(90.0, 15.0 * (1.5 ** min(self._consecutive_429 - 1, 4)))
            cooldown += random.uniform(0.3, 1.5)
            self._cooldown_until = now + cooldown
            self.min_interval_s = min(2.0, max(self.min_interval_s * 1.35, 0.35))
            if now - self._last_429_log > 5.0:
                self._last_429_log = now
                print(
                    f"[rate-limit] HTTP 429 (#{self._consecutive_429}): pausing {cooldown:.1f}s, "
                    f"pacing={self.min_interval_s:.2f}s/req",
                    file=sys.stderr,
                    flush=True,
                )
            return cooldown

    def _append_jsonl(self, rec: dict[str, Any]) -> None:
        rec_with_sf = {"storefront": self.storefront, **rec}
        line = json.dumps(rec_with_sf, ensure_ascii=False) + "\n"
        with self._cache_lock:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.cache_path, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())

    def _amp_api_direct_search(self, clean_term: str, limit: int = 10) -> list[dict[str, Any]]:
        """Direct amp-api catalog search fallback when SSR HTML structure yields no IDs."""
        url = (
            f"https://amp-api.music.apple.com/v1/catalog/{self.storefront}/search?"
            + urllib.parse.urlencode({"term": clean_term, "types": "songs", "limit": str(limit)})
        )
        for attempt in range(4):
            self._pace()
            token, tok_ver = self.token_mgr.get_token()
            req = urllib.request.Request(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Origin": "https://music.apple.com",
                    "Referer": "https://music.apple.com/",
                    "User-Agent": USER_AGENT,
                },
                method="GET",
            )
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                self._on_success()
                songs = ((payload.get("results") or {}).get("songs") or {}).get("data") or []
                return [s for s in songs if isinstance(s, dict) and s.get("id")]
            except urllib.error.HTTPError as exc:
                if exc.code == 401:
                    self.token_mgr.refresh_if_needed(tok_ver)
                    continue
                if exc.code == 429:
                    self._on_rate_limit(exc.headers.get("Retry-After") if exc.headers else None)
                    continue
                if exc.code in (400, 404):
                    return []
                time.sleep(min(10.0, 1.0 * (2**attempt)))
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
                time.sleep(min(10.0, 0.8 * (2**attempt)))
        return []

    def fetch_ssr_song_ids(self, term: str, max_ids: int = 20, max_retries: int = 10) -> list[str]:
        clean_term = re.sub(r"\s+", " ", term).strip()
        if not clean_term:
            return []
        with self._cache_lock:
            if clean_term in self._cache:
                return [str(s["id"]) for s in self._cache[clean_term] if s.get("id")]
            if clean_term in self._ssr_cache:
                return self._ssr_cache[clean_term]

        url = f"https://music.apple.com/{self.storefront}/search?" + urllib.parse.urlencode({"term": clean_term})
        last_err: Exception | None = None
        for attempt in range(max_retries):
            self._pace()
            with self._cache_lock:
                if clean_term in self._ssr_cache:
                    return self._ssr_cache[clean_term]
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    html = resp.read().decode("utf-8", errors="ignore")
                self._on_success()
                m = re.search(r'<script[^>]*id="serialized-server-data"[^>]*>(.*?)</script>', html, re.S)
                ids: list[str] = []
                if m:
                    data = json.loads(m.group(1))
                    sections = (
                        data.get("data", [{}])[0].get("data", {}).get("sections", [])
                        if isinstance(data.get("data"), list) and data.get("data")
                        else []
                    )
                    seen: set[str] = set()
                    for kind in ("trackLockup", "topSearchLockup"):
                        for sec in sections:
                            if sec.get("itemKind") != kind:
                                continue
                            for it in sec.get("items", []):
                                cd = it.get("contentDescriptor") or {}
                                if kind == "topSearchLockup" and cd.get("kind") != "song":
                                    continue
                                cid = (cd.get("identifiers") or {}).get("storeAdamID")
                                if cid and str(cid) not in seen:
                                    seen.add(str(cid))
                                    ids.append(str(cid))
                                    if len(ids) >= max_ids:
                                        break
                            if len(ids) >= max_ids:
                                break
                        if len(ids) >= max_ids:
                            break
                elif not m:
                    # SSR markup changed -> fallback to direct amp-api search
                    direct_songs = self._amp_api_direct_search(clean_term, limit=min(max_ids, 15))
                    if direct_songs:
                        ids = [str(s["id"]) for s in direct_songs]
                        with self._cache_lock:
                            for s in direct_songs:
                                self._hydrated_songs[str(s["id"])] = s
                            self._cache[clean_term] = direct_songs
                            self._ssr_cache[clean_term] = ids
                        self._append_jsonl({"term": clean_term, "fetched_at": utc_now_iso(), "songs": direct_songs})
                        return ids

                with self._cache_lock:
                    self._ssr_cache[clean_term] = ids
                self._append_jsonl({"kind": "ssr_ids", "term": clean_term, "fetched_at": utc_now_iso(), "song_ids": ids})
                return ids
            except urllib.error.HTTPError as exc:
                last_err = exc
                if exc.code == 429:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    self._on_rate_limit(retry_after)
                    continue
                if exc.code in (400, 404):
                    with self._cache_lock:
                        self._ssr_cache[clean_term] = []
                    self._append_jsonl({"kind": "ssr_ids", "term": clean_term, "song_ids": []})
                    return []
                time.sleep(min(15.0, 1.0 * (2 ** min(attempt, 4))) + random.uniform(0.1, 0.5))
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                last_err = exc
                time.sleep(min(15.0, 0.8 * (2 ** min(attempt, 4))) + random.uniform(0.1, 0.4))

        raise RuntimeError(f"Apple Music search failed after {max_retries} attempts for term={clean_term!r}: {last_err}")

    def hydrate_song_ids(self, song_ids: list[str], batch_size: int = 250, max_retries: int = 12) -> None:
        missing: list[str] = []
        with self._cache_lock:
            seen: set[str] = set()
            for sid in song_ids:
                s = str(sid)
                if s and s not in self._hydrated_songs and s not in seen:
                    seen.add(s)
                    missing.append(s)
        if not missing:
            return

        total_batches = (len(missing) + batch_size - 1) // batch_size
        for bidx in range(total_batches):
            chunk = missing[bidx * batch_size : (bidx + 1) * batch_size]
            url = f"https://amp-api.music.apple.com/v1/catalog/{self.storefront}/songs?ids=" + ",".join(chunk)
            last_err: Exception | None = None
            fetched_map: dict[str, dict[str, Any]] = {}
            for attempt in range(max_retries):
                time.sleep(0.25)
                token, tok_ver = self.token_mgr.get_token()
                req = urllib.request.Request(
                    url,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Origin": "https://music.apple.com",
                        "Referer": "https://music.apple.com/",
                        "User-Agent": USER_AGENT,
                    },
                    method="GET",
                )
                try:
                    with urllib.request.urlopen(req, timeout=25) as resp:
                        payload = json.loads(resp.read().decode("utf-8"))
                    for sobj in payload.get("data") or []:
                        if isinstance(sobj, dict) and sobj.get("id"):
                            fetched_map[str(sobj["id"])] = sobj
                    break
                except urllib.error.HTTPError as exc:
                    last_err = exc
                    if exc.code == 401:
                        self.token_mgr.refresh_if_needed(tok_ver)
                        continue
                    if exc.code == 429 or 500 <= exc.code < 600:
                        time.sleep(min(45.0, 3.0 * (2 ** min(attempt, 4))) + random.uniform(0.2, 1.0))
                        continue
                    raise
                except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                    last_err = exc
                    time.sleep(min(20.0, 1.0 * (2 ** min(attempt, 4))))
            else:
                raise RuntimeError(f"Song hydration batch failed after {max_retries} attempts: {last_err}")

            for sid in chunk:
                if sid not in fetched_map:
                    fetched_map[sid] = {}
            with self._cache_lock:
                self._hydrated_songs.update(fetched_map)
            self._append_jsonl({"kind": "hydrated_batch", "fetched_at": utc_now_iso(), "songs": fetched_map})

    def get_songs_for_term(self, term: str) -> list[dict[str, Any]]:
        clean_term = re.sub(r"\s+", " ", term).strip()
        if not clean_term:
            return []
        with self._cache_lock:
            if clean_term in self._cache:
                return self._cache[clean_term]
            sids = self._ssr_cache.get(clean_term, [])
            songs = [
                self._hydrated_songs[sid]
                for sid in sids
                if sid in self._hydrated_songs and self._hydrated_songs[sid].get("attributes")
            ]
            self._cache[clean_term] = songs
        self._append_jsonl({"term": clean_term, "fetched_at": utc_now_iso(), "songs": songs})
        return songs

    def search_songs(self, term: str, limit: int = 10, max_retries: int = 10) -> list[dict[str, Any]]:
        clean_term = re.sub(r"\s+", " ", term).strip()
        if not clean_term:
            return []
        with self._cache_lock:
            if clean_term in self._cache:
                return self._cache[clean_term]
        sids = self.fetch_ssr_song_ids(clean_term, max_ids=max(limit, 15), max_retries=max_retries)
        self.hydrate_song_ids(sids)
        return self.get_songs_for_term(clean_term)


def build_queries(track: dict[str, Any]) -> list[tuple[str, str]]:
    title = str(track.get("title") or "").strip()
    stripped = strip_subtitle(title)
    artists = [str(a).strip() for a in (track.get("artists") or []) if str(a).strip()]
    primary_artist = artists[0] if artists else ""
    if normalize_text(primary_artist) in GENERIC_ARTISTS:
        primary_artist = ""

    queries: list[tuple[str, str]] = []
    seen_terms: set[str] = set()

    def add(kind: str, term: str) -> None:
        clean = re.sub(r"\s+", " ", term).strip()
        if clean and clean not in seen_terms:
            seen_terms.add(clean)
            queries.append((kind, clean))

    if primary_artist:
        add("q1_title_artist", f"{title} {primary_artist}")
    else:
        add("q1_title_no_artist", title)

    if stripped and stripped != title and primary_artist:
        add("q2_stripped_artist", f"{stripped} {primary_artist}")

    bilingual_split = re.match(
        r"^([\u3040-\u9fff\uac00-\ud7af\s·，,]+?)\s+([A-Za-zÀ-ÿ0-9'’\-\s]{4,})$",
        stripped or title,
    )
    if bilingual_split and primary_artist:
        add("q2_bilingual_cjk_artist", f"{bilingual_split.group(1).strip()} {primary_artist}")

    alt_names: list[str] = []
    for tns in track.get("trans_names") or []:
        if str(tns).strip():
            alt_names.append(str(tns).strip())
    for alia in track.get("aliases") or []:
        if is_title_like_alias(str(alia)):
            alt_names.append(str(alia).strip())
    for alt in alt_names[:1]:
        if primary_artist:
            add("q3_trans_or_alias_artist", f"{alt} {primary_artist}")
        else:
            add("q3_trans_or_alias", alt)

    if stripped:
        add("q4_title_only", stripped)
    elif title:
        add("q4_title_only", title)

    return queries


def prefilter_candidate(ne_track: dict[str, Any], song: dict[str, Any]) -> tuple[bool, str]:
    attrs = song.get("attributes") or {}
    if attrs.get("isStreamable") is False:
        return False, "not_streamable"
    play_params = attrs.get("playParams")
    if not isinstance(play_params, dict) or not play_params.get("id"):
        return False, "missing_playParams"

    ne_dur = int(ne_track.get("duration_ms") or 0)
    ap_dur = int(attrs.get("durationInMillis") or 0)
    if ne_dur >= 60000 and 0 < ap_dur < 45000:
        return False, f"snippet_duration_{ap_dur}ms"

    ap_text = f"{attrs.get('name', '')} {attrs.get('albumName', '')}".lower()
    ne_text = f"{ne_track.get('title', '')} {ne_track.get('album', '')}".lower()
    for kw in REJECT_KEYWORDS:
        if kw in ap_text and kw not in ne_text:
            return False, f"anti_karaoke_keyword:{kw}"

    return True, "ok"


def passes_anti_homonym_guard(
    ne_track: dict[str, Any],
    attrs: dict[str, Any],
    query_kind: str,
    title_sim: float,
    exact_core: bool,
    artist_matched: bool,
    artist_kind: str,
) -> tuple[bool, str]:
    if artist_matched:
        return True, "artist_matched"

    ne_title = str(ne_track.get("title") or "")
    ne_dur = int(ne_track.get("duration_ms") or 0)
    ap_dur = int(attrs.get("durationInMillis") or 0)
    ap_title = str(attrs.get("name") or "")
    ap_artist = str(attrs.get("artistName") or "")
    ap_album = str(attrs.get("albumName") or "")

    parens = re.findall(r"[（(]([^()（）]{2,25})[)）]", ne_title)
    for p in parens:
        p_norm = normalize_text(p)
        if p_norm and (p_norm in normalize_text(ap_artist) or normalize_text(ap_artist) in p_norm):
            return True, "title_embedded_artist_match"

    if artist_kind == "composer_only_match" and ne_dur > 0 and ap_dur > 0:
        ratio = ap_dur / ne_dur
        if 0.65 <= ratio <= 1.45:
            return True, "composer_plus_duration"

    if ne_dur <= 0 or ap_dur <= 0:
        return False, "homonym_guard_missing_duration"
    dur_ratio = ap_dur / ne_dur
    if not (0.75 <= dur_ratio <= 1.25):
        return False, f"homonym_guard_duration_mismatch_{dur_ratio:.2f}x"

    ne_title_scripts = detect_script_family(ne_title)
    ne_artist_scripts = detect_script_family(" ".join(ne_track.get("artists") or []))
    ap_title_scripts = detect_script_family(ap_title)
    ap_artist_scripts = detect_script_family(ap_artist)
    ap_genre_str = " ".join(attrs.get("genreNames") or [])

    scripts_compatible = bool(ne_title_scripts & ap_title_scripts)
    if (
        "jp_kana" in (ne_title_scripts | ne_artist_scripts)
        and "jp_kana" not in (ap_title_scripts | ap_artist_scripts)
        and not any(k in ap_genre_str for k in ("J-Pop", "Anime", "动画", "古典", "Classical"))
    ):
        scripts_compatible = False
    if (
        "ko" in (ne_title_scripts | ne_artist_scripts)
        and "ko" not in (ap_title_scripts | ap_artist_scripts)
        and "K-Pop" not in ap_genre_str
    ):
        scripts_compatible = False
    if ("cjk" in ne_artist_scripts or "jp_kana" in ne_artist_scripts) and not (
        "cjk" in ap_artist_scripts
        or "jp_kana" in ap_artist_scripts
        or any(k in ap_genre_str for k in ("J-Pop", "Mandopop", "Cantopop", "Anime", "Classical", "中国", "华语", "国语", "粤语", "动画", "古典"))
    ):
        if not any(k in ap_title.lower() for k in ("op.", "bwv", "concerto", "sonata", "nocturne", "symphony", "prelude", "partita")):
            scripts_compatible = False

    if not scripts_compatible:
        return False, "homonym_guard_script_mismatch"

    if is_low_distinctiveness_title(ne_title):
        ne_title_norm = normalize_text(strip_subtitle(ne_title))
        ap_title_norm = normalize_text(strip_subtitle(ap_title))
        ne_album_norm = normalize_text(str(ne_track.get("album") or ""))
        ap_album_norm = normalize_text(ap_album)
        ne_alb_distinct = bool(ne_album_norm and ne_album_norm != ne_title_norm and not ne_album_norm.startswith(ne_title_norm + " "))
        ap_alb_distinct = bool(ap_album_norm and ap_album_norm != ap_title_norm and not ap_album_norm.startswith(ap_title_norm + " "))
        album_overlap = bool(
            ne_alb_distinct
            and ap_alb_distinct
            and len(ne_album_norm) >= 4
            and (
                ne_album_norm in ap_album_norm
                or ap_album_norm in ne_album_norm
                or difflib.SequenceMatcher(None, ne_album_norm, ap_album_norm).ratio() >= 0.72
            )
        )
        ost_hit = False
        for m in re.findall(r"[《「]([^》」]{2,20})[》」]", " ".join(ne_track.get("aliases") or [])):
            mn = normalize_text(m)
            if mn and len(mn) >= 2 and (mn in ap_album_norm or mn in normalize_text(ap_title)):
                ost_hit = True
                break
        classical_hit = any(
            k in ap_title.lower()
            for k in ("op.", "bwv", "concerto", "sonata", "nocturne", "symphony", "prelude", "partita", "la folia", "habanera", "gymnop")
        )
        if not (album_overlap or ost_hit or classical_hit):
            return False, f"homonym_guard_short_or_generic_title({strip_subtitle(ne_title)!r})"

    if query_kind == "q4_title_only":
        if not (exact_core or title_sim >= 0.94):
            return False, "homonym_guard_q4_title_not_exact"
        if not (0.80 <= dur_ratio <= 1.20):
            return False, f"homonym_guard_q4_duration_{dur_ratio:.2f}x"

    return True, "composition_evidence_passed"


def evaluate_candidate(
    ne_track: dict[str, Any],
    song: dict[str, Any],
    query_kind: str,
    query_term: str,
) -> dict[str, Any]:
    ok_pre, pre_reason = prefilter_candidate(ne_track, song)
    attrs = song.get("attributes") or {}
    ap_title = str(attrs.get("name") or "")
    ap_artist = str(attrs.get("artistName") or "")
    ap_album = str(attrs.get("albumName") or "")
    ap_album_artist = str(attrs.get("albumArtistName") or "")
    ap_composer = str(attrs.get("composerName") or "")
    ap_dur = int(attrs.get("durationInMillis") or 0)
    ap_url = str(attrs.get("url") or "")
    ap_id = str(song.get("id") or "")
    ap_album_id = extract_album_id(ap_url)

    base_info = {
        "apple_catalog_id": ap_id,
        "apple_album_id": ap_album_id,
        "apple_title": ap_title,
        "apple_artist": ap_artist,
        "apple_album": ap_album,
        "apple_duration_ms": ap_dur,
        "apple_genre_names": list(attrs.get("genreNames") or []),
        "apple_url": ap_url,
        "matched_query": query_term,
        "query_kind": query_kind,
    }

    if not ok_pre:
        return {**base_info, "tier": "rejected", "score": -1.0, "reason": pre_reason}

    artist_matched, artist_sim, artist_kind = artist_similarity(
        ne_track.get("artists") or [], ap_artist, ap_album_artist, ap_composer
    )

    ne_dur = int(ne_track.get("duration_ms") or 0)
    dur_diff = abs(ap_dur - ne_dur) if (ne_dur > 0 and ap_dur > 0) else 999999
    dur_ratio = (ap_dur / ne_dur) if (ne_dur > 0 and ap_dur > 0) else 1.0

    title_sim, exact_core, title_kind = compute_title_similarity(ne_track, ap_title)
    if not exact_core and artist_matched and query_kind != "q4_title_only" and ne_dur >= 30000:
        ne_scripts = detect_script_family(ne_track.get("title", ""))
        ap_scripts = detect_script_family(ap_title)
        if dur_diff <= 1500 and (ne_scripts != ap_scripts or title_sim >= 0.75):
            title_sim = max(title_sim, 0.89)
            title_kind = "translated_or_variant_title_exact_artist_1.5s"
        elif dur_diff <= 2500 and title_sim >= 0.80:
            title_sim = max(title_sim, 0.89)
            title_kind = "variant_title_exact_artist_2.5s"

    if title_sim < 0.84 and not exact_core:
        return {**base_info, "tier": "rejected", "score": title_sim, "reason": f"title_mismatch({title_sim:.2f})"}

    localized_artist_rescued = False
    if not artist_matched and (exact_core or title_sim >= 0.92) and dur_diff <= 6000:
        ne_title_norm = normalize_text(strip_subtitle(str(ne_track.get("title") or "")))
        ap_title_norm = normalize_text(strip_subtitle(ap_title))
        ne_alb = normalize_text(str(ne_track.get("album") or ""))
        ap_alb = normalize_text(ap_album)
        # Self-titled singles/EPs (album == title) provide zero disambiguation against unrelated homonyms.
        ne_alb_distinct = bool(ne_alb and ne_alb != ne_title_norm and not ne_alb.startswith(ne_title_norm + " "))
        ap_alb_distinct = bool(ap_alb and ap_alb != ap_title_norm and not ap_alb.startswith(ap_title_norm + " "))
        alb_sim = (
            difflib.SequenceMatcher(None, ne_alb, ap_alb).ratio()
            if (ne_alb_distinct and ap_alb_distinct and len(ne_alb) >= 4)
            else 0.0
        )
        has_valid_ne_art = any(normalize_text(a) not in GENERIC_ARTISTS for a in (ne_track.get("artists") or []))
        ne_art_scripts = detect_script_family(" ".join(ne_track.get("artists") or []))
        ap_art_scripts = detect_script_family(ap_artist)
        if (
            alb_sim >= 0.72
            or (query_kind != "q4_title_only" and artist_kind == "composer_only_match")
            or (
                query_kind != "q4_title_only"
                and has_valid_ne_art
                and dur_diff <= 1500
                and ne_dur >= 30000
                and ne_art_scripts != ap_art_scripts
            )
        ):
            artist_matched = True
            localized_artist_rescued = True
            artist_sim = 0.85
            artist_kind = "localized_artist_album_composer_or_1.5s"

    ne_title_album = f"{ne_track.get('title', '')} {ne_track.get('album', '')}"
    ap_title_album = f"{ap_title} {ap_album}"
    ne_is_live_remix = has_any_pattern(ne_title_album, LIVE_REMIX_PATTERNS)
    ap_is_live_remix = has_any_pattern(ap_title_album, LIVE_REMIX_PATTERNS)
    ne_is_inst = has_any_pattern(ne_title_album, INSTRUMENTAL_PATTERNS)
    ap_is_inst = has_any_pattern(ap_title_album, INSTRUMENTAL_PATTERNS)
    ne_is_cover = has_any_pattern(ne_title_album, COVER_PATTERNS)
    ap_is_cover = has_any_pattern(ap_title_album, COVER_PATTERNS)

    if (
        artist_matched
        and (exact_core or title_sim >= 0.88)
        and (ne_is_inst == ap_is_inst)
        and (not ap_is_live_remix or ne_is_live_remix)
        and (not ap_is_cover or ne_is_cover)
    ):
        if ne_dur > 0 and ap_dur > 0 and not (0.45 <= dur_ratio <= 2.2):
            return {**base_info, "tier": "rejected", "score": 0.5, "reason": f"tier1_duration_outlier({dur_ratio:.2f}x)"}
        exact_non_stripped = 1.0 if normalize_text(ne_track["title"]) == normalize_text(ap_title) else 0.0
        ne_alb = normalize_text(str(ne_track.get("album") or ""))
        ap_alb = normalize_text(ap_album)
        alb_bonus = 0.25 if (ne_alb and ap_alb and (ne_alb in ap_alb or ap_alb in ne_alb)) else 0.0
        dur_bonus = max(0.0, 0.3 - min(dur_diff, 30000) / 100000.0)
        score = 10.0 + exact_non_stripped + title_sim + artist_sim + alb_bonus + dur_bonus
        return {
            **base_info,
            "tier": "exact_original",
            "score": score,
            "reason": f"{title_kind};{artist_kind}" + (";localized_rescue" if localized_artist_rescued else ""),
        }

    if ap_is_live_remix and not ne_is_live_remix and (ne_is_inst == ap_is_inst) and (exact_core or title_sim >= 0.85):
        if ne_dur > 0 and ap_dur > 0 and not (0.40 <= dur_ratio <= 2.5):
            return {**base_info, "tier": "rejected", "score": 0.4, "reason": f"tier2_duration_outlier({dur_ratio:.2f}x)"}
        guard_ok, guard_reason = passes_anti_homonym_guard(
            ne_track, attrs, query_kind, title_sim, exact_core, artist_matched, artist_kind
        )
        if not guard_ok:
            return {**base_info, "tier": "rejected", "score": 0.3, "reason": guard_reason}
        ne_art_str = ", ".join(ne_track.get("artists") or []) or "unknown"
        fb_reason = (
            f"no_studio_original_available; matched_live_or_remix_by_same_artist ({ap_artist})"
            if artist_matched
            else f"original_artist_unavailable ({ne_art_str}); matched_live_or_remix_by ({ap_artist}) [{guard_reason}]"
        )
        score = 5.0 + title_sim + artist_sim + (0.2 if artist_matched else 0.0)
        return {
            **base_info,
            "tier": "live_remix_fallback",
            "score": score,
            "fallback_reason": fb_reason,
            "reason": f"{title_kind};{guard_reason}",
        }

    if (exact_core or title_sim >= 0.88) and (ne_dur == 0 or ap_dur == 0 or (0.45 <= dur_ratio <= 2.2)):
        guard_ok, guard_reason = passes_anti_homonym_guard(
            ne_track, attrs, query_kind, title_sim, exact_core, artist_matched, artist_kind
        )
        if not guard_ok:
            return {**base_info, "tier": "rejected", "score": 0.2, "reason": guard_reason}
        ne_art_str = ", ".join(ne_track.get("artists") or []) or "unknown"
        if ne_is_inst != ap_is_inst:
            inst_penalty = -0.8
            fb_reason = (
                f"vocal_version_unavailable_on_catalog; instrumental_or_alt_by ({ap_artist}) instead_of ({ne_art_str})"
            )
        else:
            inst_penalty = 0.0
            fb_reason = (
                f"original_artist_unavailable_on_catalog; alt_version_or_cover_by ({ap_artist}) instead_of ({ne_art_str}) [{guard_reason}]"
            )
        dur_bonus = max(0.0, 0.25 - min(dur_diff, 25000) / 100000.0)
        score = 2.0 + title_sim + artist_sim + dur_bonus + inst_penalty
        return {
            **base_info,
            "tier": "alt_version_fallback",
            "score": score,
            "fallback_reason": fb_reason,
            "reason": f"{title_kind};{guard_reason}",
        }

    return {**base_info, "tier": "rejected", "score": 0.1, "reason": "failed_tier_thresholds"}


def match_single_track(ne_track: dict[str, Any], source_playlists: list[dict[str, Any]], client: SearchCacheClient) -> dict[str, Any]:
    queries = build_queries(ne_track)
    tier1_candidates: list[dict[str, Any]] = []
    tier2_candidates: list[dict[str, Any]] = []
    tier3_candidates: list[dict[str, Any]] = []
    rejected_candidates: list[dict[str, Any]] = []
    total_hits = 0

    for qkind, qterm in queries:
        songs = client.search_songs(qterm, limit=10)
        total_hits += len(songs)
        for song in songs:
            ev = evaluate_candidate(ne_track, song, qkind, qterm)
            tier = ev["tier"]
            if tier == "exact_original":
                tier1_candidates.append(ev)
            elif tier == "live_remix_fallback":
                tier2_candidates.append(ev)
            elif tier == "alt_version_fallback":
                tier3_candidates.append(ev)
            else:
                rejected_candidates.append(ev)
        if tier1_candidates:
            break

    chosen: dict[str, Any] | None = None
    if tier1_candidates:
        chosen = max(tier1_candidates, key=lambda x: x["score"])
    elif tier2_candidates:
        chosen = max(tier2_candidates, key=lambda x: x["score"])
    elif tier3_candidates:
        chosen = max(tier3_candidates, key=lambda x: x["score"])

    base_record: dict[str, Any] = {
        "netease_id": ne_track["netease_id"],
        "netease_title": ne_track["title"],
        "netease_artists": ne_track["artists"],
        "netease_album": ne_track["album"],
        "netease_duration_ms": ne_track["duration_ms"],
        "source_playlists": source_playlists,
    }

    if chosen is not None:
        return {
            **base_record,
            "match_status": chosen["tier"],
            "apple_catalog_id": chosen["apple_catalog_id"],
            "apple_album_id": chosen["apple_album_id"],
            "apple_title": chosen["apple_title"],
            "apple_artist": chosen["apple_artist"],
            "apple_album": chosen["apple_album"],
            "apple_duration_ms": chosen["apple_duration_ms"],
            "apple_genre_names": chosen["apple_genre_names"],
            "apple_url": chosen["apple_url"],
            "matched_query": chosen["matched_query"],
            "match_detail": chosen["reason"],
            "fallback_reason": chosen.get("fallback_reason") if chosen["tier"] in ("live_remix_fallback", "alt_version_fallback") else None,
            "unmatched_reason": None,
        }

    top_rej = max(rejected_candidates, key=lambda x: x["score"]) if rejected_candidates else None
    if total_hits == 0:
        unmatched_reason = "no_catalog_results_for_any_query"
    elif top_rej:
        unmatched_reason = f"no_passing_candidate (top_rejected: {top_rej['reason']})"
    else:
        unmatched_reason = "no_passing_candidate"

    return {
        **base_record,
        "match_status": "unmatched",
        "apple_catalog_id": None,
        "apple_album_id": None,
        "apple_title": None,
        "apple_artist": None,
        "apple_album": None,
        "apple_duration_ms": None,
        "apple_genre_names": [],
        "apple_url": None,
        "matched_query": None,
        "fallback_reason": None,
        "unmatched_reason": unmatched_reason,
        "top_rejected_candidate": (
            {
                "apple_catalog_id": top_rej["apple_catalog_id"],
                "apple_title": top_rej["apple_title"],
                "apple_artist": top_rej["apple_artist"],
                "apple_album": top_rej["apple_album"],
                "apple_duration_ms": top_rej["apple_duration_ms"],
                "matched_query": top_rej["matched_query"],
                "reject_reason": top_rej["reason"],
            }
            if top_rej
            else None
        ),
    }


def run_catalog_search(
    snapshot_path: Path,
    cache_path: Path,
    out_path: Path,
    *,
    storefront: str = "cn",
    workers: int = 6,
    min_interval_s: float = 0.15,
    limit: int | None = None,
) -> dict[str, Any]:
    sf = normalize_storefront(storefront)
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))

    unique_tracks: dict[str, dict[str, Any]] = {}
    track_sources: dict[str, list[dict[str, Any]]] = {}
    for pl in snapshot.get("playlists", []):
        pl_info = {
            "playlist_id": pl["playlist_id"],
            "canonical_name": pl["canonical_name"],
            "request_alias": pl.get("request_alias", pl["canonical_name"]),
            "is_liked": bool(pl.get("is_liked")),
        }
        for t in pl.get("tracks", []):
            nid = str(t["netease_id"])
            if nid not in unique_tracks:
                unique_tracks[nid] = t
            track_sources.setdefault(nid, []).append(pl_info)

    items = list(unique_tracks.items())
    if limit is not None:
        items = items[:limit]

    token_mgr = AppleTokenManager(storefront=sf)
    client = SearchCacheClient(cache_path=cache_path, token_mgr=token_mgr, storefront=sf, min_interval_s=min_interval_s)
    if items:
        token_mgr.get_token()

    track_queries = {nid: build_queries(track) for nid, track in items}
    tier1_done: set[str] = set()
    t0 = time.monotonic()
    max_waves = max((len(q) for q in track_queries.values()), default=0)

    for wave_idx in range(max_waves):
        pending_terms: list[str] = []
        seen_wave_terms: set[str] = set()
        for nid, _ in items:
            if nid in tier1_done:
                continue
            qs = track_queries[nid]
            if wave_idx >= len(qs):
                continue
            _, qterm = qs[wave_idx]
            if qterm not in seen_wave_terms and qterm not in client._cache and qterm not in client._ssr_cache:
                seen_wave_terms.add(qterm)
                pending_terms.append(qterm)

        if pending_terms:
            print(
                f"[wave {wave_idx + 1}] Fetching {len(pending_terms)} uncached Apple Music ({sf}) queries...",
                file=sys.stderr,
                flush=True,
            )
            done_q = 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(client.fetch_ssr_song_ids, qt, 20) for qt in pending_terms]
                for fut in concurrent.futures.as_completed(futs):
                    fut.result()
                    done_q += 1
                    if done_q % 150 == 0 or done_q == len(pending_terms):
                        print(
                            f"[wave {wave_idx + 1}] SSR {done_q}/{len(pending_terms)} ({time.monotonic() - t0:.1f}s)",
                            file=sys.stderr,
                            flush=True,
                        )

        wave_song_ids: list[str] = []
        wave_terms_to_materialize: list[str] = []
        for nid, _ in items:
            if nid in tier1_done:
                continue
            qs = track_queries[nid]
            if wave_idx >= len(qs):
                continue
            _, qterm = qs[wave_idx]
            if qterm not in client._cache:
                wave_terms_to_materialize.append(qterm)
                wave_song_ids.extend(client._ssr_cache.get(qterm, []))

        if wave_song_ids:
            client.hydrate_song_ids(wave_song_ids, batch_size=250)
        for qterm in dict.fromkeys(wave_terms_to_materialize):
            client.get_songs_for_term(qterm)

        for nid, track in items:
            if nid in tier1_done:
                continue
            qs = track_queries[nid]
            if wave_idx >= len(qs):
                continue
            qkind, qterm = qs[wave_idx]
            for song in client._cache.get(qterm, []):
                ev = evaluate_candidate(track, song, qkind, qterm)
                if ev["tier"] == "exact_original":
                    tier1_done.add(nid)
                    break

        print(
            f"[wave {wave_idx + 1}] Complete: {len(tier1_done)}/{len(items)} tracks have Tier 1 match ({time.monotonic() - t0:.1f}s)",
            file=sys.stderr,
            flush=True,
        )

    results = {nid: match_single_track(track, track_sources[nid], client) for nid, track in items}
    ordered_matches = {nid: results[nid] for nid, _ in items}
    counts: dict[str, int] = {
        "exact_original": 0,
        "live_remix_fallback": 0,
        "alt_version_fallback": 0,
        "unmatched": 0,
    }
    for rec in ordered_matches.values():
        counts[rec["match_status"]] = counts.get(rec["match_status"], 0) + 1

    output = {
        "generated_at": utc_now_iso(),
        "storefront": sf,
        "total_unique_tracks": len(ordered_matches),
        "summary": counts,
        "matches": ordered_matches,
    }
    atomic_write_json(out_path, output)
    return output

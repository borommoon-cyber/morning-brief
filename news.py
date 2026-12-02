# =====================================================================
# news.py  ―  아침 브리핑 생성 스크립트
# ---------------------------------------------------------------------
# 하는 일
#   1. 구글 뉴스 RSS에서 카드별 기사를 모은다
#   2. 기간·제외 단어·중복을 걸러낸다
#   3. 야구는 날짜별로 경기 결과 기사 1건씩 고른다
#   4. template.html 에 결과를 끼워 넣어 docs/index.html 로 저장한다
#
# 실행 방법
#   로컬:   pip install -r requirements.txt  →  python news.py
#   자동:   GitHub Actions 가 매일 아침 대신 실행 (.github/workflows/daily.yml)
# =====================================================================

import html                                    # 특수문자 처리 (&amp; → & 등)
import re                                      # 정규식 (제목 정리, 점수 찾기)
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote                 # 검색어를 URL 에 넣을 수 있게 변환

import feedparser                              # RSS 읽는 라이브러리

import config                                  # 같은 폴더의 config.py

# ---------------------------------------------------------------------
# 공통 값
# ---------------------------------------------------------------------
# GitHub 서버는 UTC(영국 시간) 기준이라, 한국 시간(UTC+9)을 직접 지정한다.
KST = timezone(timedelta(hours=9))
NOW = datetime.now(KST)

# 일부 사이트는 프로그램 접속을 막기 때문에 브라우저처럼 이름을 붙여 요청한다.
USER_AGENT = "Mozilla/5.0 (morning-brief)"

# 이 스크립트가 있는 폴더 (어디서 실행하든 경로가 꼬이지 않도록)
BASE_DIR = Path(__file__).parent


# =====================================================================
# 1. 뉴스 수집
# =====================================================================
def fetch_feed(url: str, label: str) -> list[dict]:
    """
    RSS 주소에서 기사를 가져온다. (구글 뉴스 검색 결과 / 섹션 피드 공통)

    구글이 보내준 순서를 그대로 유지한다.
    검색·섹션 피드 모두 구글이 중요하다고 판단한 기사를 앞에 놓기 때문에,
    이 순서 자체가 '주요 뉴스' 정보가 된다.

    반환값: [{"title", "link", "source", "when", "order"}, ...]
            order = 구글이 매긴 순위 (0이 가장 위)
    """
    try:
        feed = feedparser.parse(url, agent=USER_AGENT)
    except Exception as e:
        print(f"[실패] {label}: {e}")
        return []

    articles = []
    for order, entry in enumerate(feed.entries):
        published = entry.get("published_parsed")
        if not published:
            continue

        title = html.unescape(entry.get("title", "")).strip()
        source = entry.get("source", {}).get("title", "")

        # 구글 뉴스 제목은 "기사 제목 - 언론사" 형태라 뒤의 언론사 부분을 뗀다.
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3]

        articles.append({
            "title": title,
            "link": entry.get("link", ""),
            "source": source,
            "when": datetime(*published[:6], tzinfo=timezone.utc).astimezone(KST),
            "order": order,
        })

    print(f"[수집] {len(articles):3d}건  {label}")
    return articles


def search_url(query: str, days: int) -> str:
    """키워드 검색 RSS 주소를 만든다."""
    return ("https://news.google.com/rss/search?q="
            + quote(f"{query} when:{days}d")
            + "&hl=ko&gl=KR&ceid=KR:ko")


def topic_url(browser_url: str) -> str:
    """
    구글 뉴스 섹션 주소를 RSS 주소로 바꾼다.
    브라우저 주소:  https://news.google.com/topics/CAAq....?hl=ko...
    RSS 주소:      https://news.google.com/rss/topics/CAAq....?hl=ko&gl=KR&ceid=KR:ko
    """
    topic_id = browser_url.split("/topics/")[1].split("?")[0].split("/")[0]
    return (f"https://news.google.com/rss/topics/{topic_id}"
            "?hl=ko&gl=KR&ceid=KR:ko")


# ---------------------------------------------------------------------
# 비슷한 기사 묶기 (보도량 = 화제성의 대용 지표)
# ---------------------------------------------------------------------
# 제목 비교에서 무시할 단어 (기사 성격을 나타내는 말들)
STOPWORDS = {"속보", "단독", "종합", "포토", "영상", "사진", "그래픽", "뉴스",
             "기자", "오늘", "내일", "일보", "인터뷰", "칼럼", "사설"}

# 두 기사를 같은 사건으로 볼 기준 (0~1, 높을수록 깐깐하게 묶음)
#   낮추면 더 많이 묶이고(중복 감소), 높이면 덜 묶인다(다른 기사가 합쳐질 위험 감소).
CLUSTER_THRESHOLD = 0.45

# 제목 앞뒤의 [속보], (종합) 같은 꼬리표
TAG_PATTERN = re.compile(r"\[[^\]]*\]|\([^)]*\)|【[^】]*】|<[^>]*>")

# 같은 뜻의 다른 표기
SYNONYMS = {"美": "미국", "中": "중국", "日": "일본", "北": "북한", "軍": "군",
            "證": "증권", "與": "여당", "野": "야당"}


def bigrams(text: str) -> set:
    """한글/영문 단어를 두 글자씩 잘라 모은다. (예: '소비자물가' → 소비, 비자, 자물, 물가)"""
    out = set()
    for w in re.findall(r"[가-힣]+|[a-z]+", text.lower()):
        if w in STOPWORDS:
            continue
        out.update(w[i:i + 2] for i in range(len(w) - 1))
    return out


def title_features(title: str, ignore: set) -> set:
    """
    제목을 비교용 조각 묶음으로 바꾼다.
      · 두 글자 조각: '물가상승률'과 '물가'처럼 붙여 쓴 말도 겹치는 부분을 찾는다
      · 숫자: '2.7%', '5,400억'처럼 사건을 특정하는 숫자 ('5,400' = '5400')
      · '지난달' → 실제 달 이름 ('11월'), 美 → 미국 등 표기 통일
      · ignore: 카드 검색어 조각 (두산 카드에서 '두산'이 모든 기사를 묶지 않도록)
    """
    t = TAG_PATTERN.sub(" ", title)
    last_month = (NOW.month - 2) % 12 + 1
    t = t.replace("지난달", f"{last_month}월").replace("전월", f"{last_month}월")
    t = t.replace("이번달", f"{NOW.month}월").replace("이달", f"{NOW.month}월")
    for k, v in SYNONYMS.items():
        t = t.replace(k, v)
    t = re.sub(r"(\d),(\d)", r"\1\2", t)
    nums = {"#" + n for n in re.findall(r"\d+(?:\.\d+)?", t)}
    return (bigrams(t) - ignore) | nums


# 카드 기사의 이 비율 이상에 들어 있는 조각은 비교에서 뺀다.
# (두산 카드의 '두산'처럼 거의 모든 기사에 있는 말이 서로 다른 기사를 묶지 않도록)
COMMON_RATIO = 0.4


def cluster_articles(articles: list[dict]) -> list[dict]:
    """
    제목이 비슷한 기사끼리 묶는다.
    같은 사건을 여러 언론사가 보도했다면 그만큼 중요한 뉴스로 본다.

    비슷함 = 겹치는 조각 수 ÷ 더 짧은 제목의 조각 수
    두 기사가 기준 이상으로 비슷하면 같은 묶음 (A~B, B~C 이면 A·B·C 한 묶음).
    묶음 안 기사 순서는 입력 순서를 유지한다.

    반환값: [{"items": [기사, ...]}, ...]
    """
    feats = [title_features(a["title"], set()) for a in articles]

    # 대부분의 기사에 공통으로 있는 조각 제거
    df = {}
    for f in feats:
        for x in f:
            df[x] = df.get(x, 0) + 1
    limit = max(5, len(articles) * COMMON_RATIO)
    common = {x for x, n in df.items() if n > limit}
    feats = [f - common for f in feats]

    # 비슷한 쌍끼리 같은 묶음으로 (union-find)
    parent = list(range(len(articles)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(articles)):
        if not feats[i]:
            continue
        for j in range(i):
            if not feats[j]:
                continue
            score = len(feats[i] & feats[j]) / min(len(feats[i]), len(feats[j]))
            if score >= CLUSTER_THRESHOLD:
                parent[root(i)] = root(j)

    groups = {}
    for i, a in enumerate(articles):
        groups.setdefault(root(i), []).append(a)
    return [{"items": items} for items in groups.values()]


def normalize(title: str) -> str:
    """중복 판별용 키. 특수문자·공백을 지우고 앞 30글자만 비교한다."""
    return re.sub(r"[\W_]+", "", title.lower())[:30]


# ---------------------------------------------------------------------
# 언론사 순위 (config.PRESS_RANK)
# ---------------------------------------------------------------------
UNRANKED = 10_000          # 목록에 없는 언론사의 순위 (맨 뒤)
unranked_seen = set()      # 로그로 알려줄 '순위 밖 언론사' 이름들


def press_key(name: str) -> str:
    """언론사 이름 비교용 키: 소문자로, 공백·기호 제거."""
    return re.sub(r"[\W_]+", "", (name or "").lower())


def build_press_table() -> dict:
    """'정규화한 이름 → 순위(0부터)' 표를 만든다. 별칭도 같은 순위로 등록."""
    table = {}
    for i, name in enumerate(config.PRESS_RANK):
        table.setdefault(press_key(name), i)
        for alias in getattr(config, "PRESS_ALIASES", {}).get(name, []):
            table.setdefault(press_key(alias), i)
    return table


PRESS_TABLE = build_press_table()


def press_rank(source: str) -> int:
    """
    언론사 이름의 순위를 돌려준다. (0 = 1위, 목록에 없으면 UNRANKED)
    정확히 같은 이름을 먼저 찾고, 없으면 끝의 '뉴스/news'를 뗀 이름으로 찾는다.
    (예: "JTBC 뉴스" → JTBC, "KBS News" → KBS. 단 "연합뉴스"는 그대로 연합뉴스)
    """
    key = press_key(source)
    if key in PRESS_TABLE:
        return PRESS_TABLE[key]
    for suffix in ("뉴스", "news"):
        if key.endswith(suffix) and key[: -len(suffix)] in PRESS_TABLE:
            return PRESS_TABLE[key[: -len(suffix)]]
    if source:
        unranked_seen.add(source)
    return UNRANKED


def rank_by_press(articles: list[dict], mode: str) -> list[dict]:
    """
    언론사 순위대로 기사를 정렬하고, 같은 내용은 가장 높은 순위 언론사 기사만 남긴다.

      1) 높은 순위 언론사 기사부터 차례로 '같은 내용 묶음'을 만든다.
         → 1위 기사가 먼저 묶음을 만들고, 뒤 순위의 같은 내용은 그 묶음에 흡수된다.
      2) 묶음마다 대표 = 묶음 안에서 순위가 가장 높은 언론사 기사.
      3) 대표 언론사 순위 → (같은 언론사끼리는) 카드의 rank 방식 순서로 정렬.
    """
    for a in articles:
        a["press"] = press_rank(a["source"])

    # 순위 높은 언론사 → 같은 언론사면 최신 기사가 먼저 묶음의 중심이 되도록
    seeded = sorted(articles, key=lambda a: (a["press"], -a["when"].timestamp()))
    clusters = cluster_articles(seeded)

    order_by = getattr(config, "ORDER_BY", "coverage")

    ordered = []
    for c in clusters:
        best = min(x["press"] for x in c["items"])
        if best == UNRANKED and getattr(config, "PRESS_ONLY", False):
            continue
        # 대표: 최고 순위 언론사 기사 중 가장 최신
        rep = max((x for x in c["items"] if x["press"] == best),
                  key=lambda x: x["when"])
        # 보도량 = 이 내용을 다룬 서로 다른 언론사 수 (같은 언론사 여러 건은 1곳)
        count = len({press_key(x["source"]) for x in c["items"]})
        if count > 1:
            rep = dict(rep, source=f'{rep["source"]} 외 {count - 1}곳')
        newest = max(x["when"].timestamp() for x in c["items"])
        if mode == "recent":
            tie = (-rep["when"].timestamp(),)
        elif mode == "top":
            tie = (min(x["order"] for x in c["items"]),)
        else:  # "cluster": 보도량 많은 순 → 최신순
            tie = (-count, -newest)

        if order_by == "press":
            # 언론사 순위 먼저 → 같은 언론사끼리는 카드의 rank 방식
            key = (best,) + tie
        else:
            # "coverage": 보도량(언론사 수) 많은 순 → 같으면 언론사 순위 → 최신순
            key = (-count, best, -newest)
        ordered.append((key, rep))

    ordered.sort(key=lambda t: t[0])
    return [rep for _, rep in ordered]


# =====================================================================
# 2. 뉴스 카드 만들기
# =====================================================================
def build_news_cards() -> list[dict]:
    """
    config.NEWS 의 카드마다 기사를 모아 정렬한다.

    정렬 방식(rank)
      "top"     : 구글이 매긴 순서 그대로 (섹션 피드에 적합)
      "cluster" : 여러 언론사가 다룬 기사를 위로 (검색 결과에 적합)
      "recent"  : 최신순

    반환값: [{"title": 카드제목, "items": [기사, ...]}, ...]
    """
    cutoff = NOW - timedelta(hours=config.NEWS_HOURS)
    seen = set()          # 카드 간 중복 방지
    cards = []

    for card in config.NEWS:
        # --- (1) 가져오기: 섹션 주소가 있으면 섹션, 없으면 키워드 검색 ---
        if card.get("topic_url"):
            url, label = topic_url(card["topic_url"]), f'{card["title"]} (섹션)'
        else:
            url, label = search_url(card["query"], days=2), card["query"]
        articles = fetch_feed(url, label)

        # --- (2) 기간·제외 단어로 걸러내기 ---
        kept = [
            a for a in articles
            if a["when"] >= cutoff
            and not any(w in a["title"] for w in card["exclude"])
        ]

        # --- (3) 정렬: 언론사 순위가 먼저, 같은 언론사 안에서는 rank 방식 ---
        #   같은 내용은 가장 높은 순위 언론사 기사 하나만 남긴다.
        #   (회색 글씨 "외 N곳" = 같은 내용을 다룬 다른 언론사 수)
        ordered = rank_by_press(kept, card.get("rank", "cluster"))

        # --- (4) 중복 제거 후 개수 제한 ---
        picked = []
        for a in ordered:
            key = normalize(a["title"])
            if key in seen:
                continue
            seen.add(key)
            picked.append(a)
            if len(picked) >= config.NEWS_MAX:
                break

        cards.append({"title": card["title"], "items": picked})

    return cards


# =====================================================================
# 3. 야구 경기 결과 만들기
# =====================================================================
# 경기 결과 기사로 볼 만한 단어들
# (점수가 없어도 이런 단어가 있으면 결과 기사로 판단)
RESULT_PATTERN = re.compile(
    r"\d{1,2}\s*[-:대]\s*\d{1,2}"
    r"|꺾|제압|승리|패배|연승|연패|역전|완승|완패|끝내기|무승부|위닝|루징|스윕"
)


def build_baseball() -> list[dict]:
    """
    팀별로 최근 경기 결과 기사를 날짜당 1건씩 골라 최근 N경기를 만든다.

    반환값: [{"title": 팀이름, "items": [기사, ...]}, ...]
    """
    teams = []

    for team in config.BASEBALL:
        articles = sorted(
            fetch_feed(search_url(team["query"], days=config.BASEBALL_DAYS), team["title"]),
            key=lambda a: a["when"],
            reverse=True,
        )

        # 날짜 → 기사 (기사가 최신순이므로 날짜별 첫 기사만 남는다)
        by_date = {}

        for a in articles:
            title = a["title"]

            # (1) 팀 이름이 제목에 없으면 다른 팀 기사일 가능성이 높음
            if team["must"] not in title:
                continue

            # (2) must_any 단어 중 하나도 없으면 제외 (예: "승" 또는 "패")
            if team.get("must_any") and not any(w in title for w in team["must_any"]):
                continue

            # (3) must_digit 패턴(점수)이 없으면 제외
            if team.get("must_digit") and not re.search(team["must_digit"], title):
                continue

            # (4) 경기 결과 기사가 아니면 제외 (인터뷰, 트레이드 소식 등)
            if not RESULT_PATTERN.search(title):
                continue

            date = a["when"].date()
            if date not in by_date:
                by_date[date] = a

        # 최신 날짜부터 N경기만 남긴다.
        recent_dates = sorted(by_date.keys(), reverse=True)[: config.BASEBALL_GAMES]
        teams.append({"title": team["title"],
                      "items": [by_date[d] for d in recent_dates]})

    return teams


# =====================================================================
# 4. HTML 만들기
# =====================================================================
def esc(text: str) -> str:
    """HTML 안에 넣을 문자열의 <, >, " 등을 안전하게 바꾼다."""
    return html.escape(text or "")


def time_ago(when: datetime) -> str:
    """기사 시각을 '3시간 전' 같은 형태로 바꾼다."""
    minutes = int((NOW - when).total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 1)}분 전"
    if minutes < 60 * 24:
        return f"{minutes // 60}시간 전"
    return f"{when.month}/{when.day}"


def news_item_html(a: dict) -> str:
    """뉴스 카드의 기사 한 줄. (칸을 넘치는 기사는 카드 안에서 스크롤)"""
    return (
        f'<li>'
        f'<a href="{esc(a["link"])}" target="_blank" rel="noopener" title="{esc(a["title"])}">'
        f'{esc(a["title"])}</a>'
        f'<span class="meta">{esc(a["source"])} · {time_ago(a["when"])}</span>'
        f'</li>'
    )


def game_item_html(a: dict) -> str:
    """야구 칸의 경기 한 줄: 날짜 + 기사 제목"""
    return (
        f'<li><em>{a["when"].month}/{a["when"].day}</em>'
        f'<a href="{esc(a["link"])}" target="_blank" rel="noopener" title="{esc(a["title"])}">'
        f'{esc(a["title"])}</a></li>'
    )


def render(cards: list[dict], teams: list[dict]) -> str:
    """수집 결과를 template.html 에 끼워 넣어 완성된 HTML 문자열을 만든다."""
    blocks = []

    # --- 뉴스 카드 5개 ---
    for card in cards:
        rows = "".join(news_item_html(a) for a in card["items"]) \
            or '<li class="empty">최근 24시간 동안 새 기사가 없습니다.</li>'
        blocks.append(
            f'<section class="card"><h2>{esc(card["title"])}</h2><ul>{rows}</ul></section>'
        )

    # --- 6번째 칸: 야구 (위/아래 반씩) ---
    halves = []
    for team in teams:
        rows = "".join(game_item_html(a) for a in team["items"]) \
            or '<li class="empty">최근 경기 기사를 찾지 못했습니다.</li>'
        halves.append(
            f'<div class="half">'
            f'<h2>{esc(team["title"])} <small>최근 {config.BASEBALL_GAMES}경기</small></h2>'
            f'<ul class="games">{rows}</ul></div>'
        )
    blocks.append(f'<section class="card split">{"".join(halves)}</section>')

    # --- 템플릿의 {{...}} 자리를 실제 값으로 바꾸기 ---
    weekday = "월화수목금토일"[NOW.weekday()]
    template = (BASE_DIR / "template.html").read_text(encoding="utf-8")
    return (
        template
        .replace("{{DATE}}", f"{NOW.month}월 {NOW.day}일 ({weekday})")
        .replace("{{UPDATED}}", NOW.strftime("%H:%M"))
        .replace("{{CARDS}}", "\n".join(blocks))
    )


# =====================================================================
# 5. 실행
# =====================================================================
if __name__ == "__main__":
    cards = build_news_cards()
    teams = build_baseball()

    # 순위 목록에 없는 언론사 이름 (config.PRESS_ALIASES 에 추가할 때 참고)
    if unranked_seen:
        print("[순위 밖 언론사] " + ", ".join(sorted(unranked_seen)))

    # GitHub Pages 는 docs 폴더의 index.html 을 웹페이지로 보여준다.
    output = BASE_DIR / "docs" / "index.html"
    output.parent.mkdir(exist_ok=True)
    output.write_text(render(cards, teams), encoding="utf-8")

    print(f"[완료] {output} 저장")

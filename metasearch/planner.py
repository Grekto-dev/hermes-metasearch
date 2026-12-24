"""Decide what a query needs: language, intent, freshness, depth, providers, phrasings, objective."""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass, field

TIERS = ("quick", "standard", "deep")
CORE = ("exa", "parallel", "perplexity", "keenable")

_STOP = {
    "pt": set("a o as os um uma uns umas de do da dos das em no na nos nas por pelo pela pelos pelas para pra com sem sob sobre entre e ou mas que "
              "se ao aos à às é são foi ser está estão como qual quais quando onde quem quanto quantos porque isso este esta esse essa seu sua "
              "seus suas não já mais muito há tem ter pode me eu você ele ela eles elas lhe até após desde também foram existe existem".split()),
    "en": set("a an the of in on at by for with without from to and or but that this these those is are was were be been being as how what which "
              "when where who why does do did can could should would it its their there about into than then not no my your i you we they have has".split()),
    "es": set("el la los las un una unos unas de del en por para con sin sobre entre y o pero que se al es son fue ser está están como cuál cuáles "
              "cuando donde quién qué cómo su sus no ya más muy hay tiene lo le".split()),
}
_PT_ONLY = set("não são você está também até após então ção ções lei leis qual quais melhor melhores brasil brasileiro brasileira preço notícias "
               "pesquisa sobre jurisprudência súmula acórdão uma dos das pelo pela".split())

_INTENTS: dict[str, str] = {
    "legal": r"\b(lei|leis|decreto|s[uú]mulas?|jurisprud[eê]ncia|ac[oó]rd[aã]os?|stf|stj|tst|tse|trf\d?|tj[a-z]{2}|cnj|carf|tcu|oab|tese|tema \d+|"
             r"repercuss[aã]o geral|recurso (especial|extraordin[aá]rio)|resp|adi|adpf|adc|habeas|c[oó]digo (civil|penal|de processo|de defesa|tribut[aá]rio)|"
             r"cpc|cpp|clt|cdc|lgpd|constitui[cç][aã]o|constitucional|inconstitucional\w*|art(igo|\.)? ?\d+|processual|prescri[cç][aã]o|usucapi[aã]o|"
             r"responsabilidade civil|tribut[aá]ri[oa]|trabalhista|previdenci[aá]ri[oa]|licita[cç][oõ]es|norma|marco (civil|legal)|penal|contrato|"
             r"statute|case law|supreme court|court ruling|gdpr|regulation|legislation|juris\w*)\b",
    "academic": r"\b(estudos?|pesquisas? (cient|acad)\w*|artigos? (cient|acad)\w*|revis[aã]o (sistem[aá]tica|da literatura|integrativa)|meta-?an[aá]lise|"
                r"disserta[cç][aã]o|tese de doutorado|peri[oó]dico|scielo|literatura|estado da arte|evid[eê]ncias?|referencial te[oó]rico|"
                r"papers?|stud(y|ies)|systematic review|meta-?analysis|literature|arxiv|doi|state of the art|survey|preprint|dataset|benchmark)\b",
    "medical": r"\b(doen[cç]a|tratamento|sintomas?|diagn[oó]stico|medicamento|f[aá]rmaco|vacinas?|c[aâ]ncer|diabetes|cl[ií]nic[oa]|terapia|dose|"
               r"efeitos? (colaterais|advers\w*)|anvisa|sus|epidemiolog\w*|cardiovascular|obesidade|semaglutida|tirzepatida|hipertens[aã]o|"
               r"disease|treatment|symptoms?|drug|vaccine|cancer|clinical|trial|therapy|patients?|mortality|semaglutide|tirzepatide)\b",
    "tech": r"\b(python|javascript|typescript|rust|golang|java|c\+\+|linux|docker|kubernetes|postgres\w*|sqlite|sql|api|sdk|github|npm|pip|react|node|"
            r"bug|erro|error|exception|traceback|framework|biblioteca|library|deploy|asyncio|cuda|gpu|kernel|systemd|config\w*|install\w*|"
            r"comfyui|llm|regex|css|html|http|tcp|compil\w*|debug\w*|benchmark|open.?source)\b",
    "news": r"\b(hoje|ontem|agora|[uú]ltim[ao]s?( not[ií]cias?| hora)?|not[ií]cias?|recentes?|esta semana|este m[eê]s|atualidades?|aconteceu|anunciou|anuncia|"
            r"today|yesterday|latest|breaking|news|this week|this month|recent|announced)\b",
}
_INTENT_RE = {name: re.compile(pattern, re.IGNORECASE) for name, pattern in _INTENTS.items()}
_FRESH = re.compile(r"\b(atual(izad[oa]s?|mente)?|vigente|vers[aã]o mais recente|current|up.to.date|newest|pre[cç]os?|cota[cç][aã]o|price|lan[cç]amento|release)\b", re.I)
_DEEP = re.compile(r"\b(panorama|compar(ar|a[cç][aã]o|ativo|e|ison)|versus|vs\.?|estado da arte|state of the art|revis[aã]o|an[aá]lise|investig\w+|"
                   r"aprofund\w+|abrangente|comprehensive|in.depth|controv[eé]rsias?|diverg[eê]ncias?|jurisprud[eê]ncia|pros e contras|trade.?offs?)\b", re.I)
_NAVIGATIONAL = re.compile(r"\b(site oficial|p[aá]gina oficial|homepage|official (site|website|page)|download|documenta[cç][aã]o oficial|official docs?)\b", re.I)

# Acronyms whose long form reaches pages the short form misses.
_LONG_FORMS = {
    "stf": "Supremo Tribunal Federal", "stj": "Superior Tribunal de Justiça", "tst": "Tribunal Superior do Trabalho", "tse": "Tribunal Superior Eleitoral",
    "tcu": "Tribunal de Contas da União", "cnj": "Conselho Nacional de Justiça", "cdc": "Código de Defesa do Consumidor",
    "lgpd": "Lei Geral de Proteção de Dados Lei 13.709", "cpc": "Código de Processo Civil", "cpp": "Código de Processo Penal", "clt": "Consolidação das Leis do Trabalho",
    "ctn": "Código Tributário Nacional", "anpd": "Autoridade Nacional de Proteção de Dados", "adi": "ação direta de inconstitucionalidade",
    "adpf": "arguição de descumprimento de preceito fundamental", "resp": "recurso especial", "irdr": "incidente de resolução de demandas repetitivas",
    "sus": "Sistema Único de Saúde", "anvisa": "Agência Nacional de Vigilância Sanitária", "ibge": "Instituto Brasileiro de Geografia e Estatística",
    "bndes": "Banco Nacional de Desenvolvimento Econômico e Social", "ia": "inteligência artificial",
}

OFFICIAL_DOMAINS = {
    "legal:pt": ["planalto.gov.br", "stf.jus.br", "stj.jus.br", "tst.jus.br", "cnj.jus.br", "camara.leg.br", "senado.leg.br", "in.gov.br", "tse.jus.br",
                 "tcu.gov.br", "gov.br", "jus.br"],
    "medical:pt": ["gov.br", "fiocruz.br", "scielo.br", "bvsalud.org", "who.int", "paho.org", "inca.gov.br", "nih.gov", "cochranelibrary.com"],
    "medical:en": ["nih.gov", "who.int", "cdc.gov", "fda.gov", "ema.europa.eu", "cochranelibrary.com", "nejm.org", "thelancet.com", "nice.org.uk"],
    "academic:pt": ["scielo.br", "usp.br", "unicamp.br", "ufrj.br", "ufmg.br", "unb.br", "ufsc.br", "ufrgs.br", "capes.gov.br", "bvsalud.org", "ibict.br"],
}


def fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


def tokens(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def detect_lang(text: str) -> str:
    words = tokens(text)
    scores = {lang: sum(w in stop for w in words) for lang, stop in _STOP.items()}
    scores["pt"] += 2 * sum(w in _PT_ONLY for w in words) + 2 * len(re.findall(r"[ãõ]|ç", text.lower())) + len(re.findall(r"[âêôáéíóú]", text.lower()))
    scores["es"] += 3 * len(re.findall(r"[ñ¿¡]", text)) + 2 * sum(w.endswith(("ción", "ciones")) for w in words)
    scores["en"] += sum(w.endswith(("ing", "tion", "ness")) for w in words)
    best = max(scores, key=scores.get)
    if scores[best] == 0:
        return "pt" if any(w in _LONG_FORMS for w in words) else "en"
    return best


@dataclass
class Plan:
    raw: str
    query: str  # free text without operators
    lang: str
    intents: list[str]
    tier: str
    providers: list[str]
    variants: list[str]
    objective: str
    after: str | None = None
    fresh: bool = False
    include_domains: list[str] = field(default_factory=list)
    exclude_domains: list[str] = field(default_factory=list)
    phrases: list[str] = field(default_factory=list)
    official: list[str] = field(default_factory=list)  # domains for the primary-source pass
    navigational: bool = False
    facets: bool = False  # the variants are sub-questions written by the agent, not rule-based rephrasings

    @property
    def intent(self) -> str:
        return self.intents[0] if self.intents else "general"


def _operators(query: str) -> tuple[str, list[str], list[str], list[str]]:
    include = [d.lower() for d in re.findall(r"(?<![-\w])site:([\w.-]+)", query, re.I)]
    exclude = [d.lower() for d in re.findall(r"-site:([\w.-]+)", query, re.I)]
    phrases = re.findall(r'"([^"]{3,})"', query)
    text = re.sub(r"-?\bsite:\S+|\b(AND|OR|NOT)\b", " ", query)
    return re.sub(r"\s+", " ", text).strip() or query, include, exclude, phrases


def content_words(text: str, lang: str) -> list[str]:
    stop = _STOP.get(lang, set())
    return [w for w in re.findall(r"[\w.+#-]*\w", text) if w.lower() not in stop]


def expand(query: str, lang: str, intents: list[str], today: dt.date, fresh: bool) -> list[str]:
    """Rule-based rephrasings: long forms, keyword core, dated and source-seeking forms. No model needed."""
    out: list[str] = []
    long_form, changed = query, False
    if lang == "pt":
        for word in dict.fromkeys(re.findall(r"\b[A-Za-z]{2,6}\b", query)):
            full = _LONG_FORMS.get(word.lower())
            if full and (word.isupper() or len(word) > 3) and fold(full) not in fold(query):
                long_form, changed = re.sub(rf"\b{word}\b", full, long_form), True
    if changed:
        out.append(long_form)
    core = " ".join(content_words(query, lang)[:12])
    if core and len(core) < 0.8 * len(query):
        out.append(core)
    if "legal" in intents and lang == "pt":
        out.append(f"{core} jurisprudência acórdão íntegra")
    elif "medical" in intents or "academic" in intents:
        out.append(f"{core} {'revisão sistemática estudo' if lang == 'pt' else 'systematic review study'}")
    elif (fresh or "news" in intents) and str(today.year) not in core:
        out.append(f"{core} {today.year}")
    elif "tech" in intents:
        out.append(f"{core} {'documentação oficial' if lang == 'pt' else 'official documentation'}")
    seen, unique = {fold(query)}, []
    for item in out:
        if fold(item) not in seen:
            seen.add(fold(item))
            unique.append(item)
    return unique


def objective(query: str, lang: str, intents: list[str], fresh: bool, today: dt.date) -> str:
    """Natural-language brief for the indexes that rank by goal (Exa, Parallel, Keenable)."""
    pt = lang == "pt"
    prefer = {
        "legal": ("texto oficial da norma, acórdãos, teses e notícias dos próprios tribunais; depois análise jurídica assinada",
                  "the official text, court decisions and the courts' own pages; then signed legal analysis"),
        "academic": ("artigos científicos, revisões e teses com autoria e periódico identificados", "peer-reviewed papers, reviews and theses with named authors"),
        "medical": ("diretrizes, agências sanitárias, ensaios clínicos e revisões sistemáticas", "guidelines, health agencies, clinical trials and systematic reviews"),
        "tech": ("documentação oficial, repositórios, notas de versão e relatos técnicos verificáveis", "official documentation, repositories, release notes and verifiable technical write-ups"),
        "news": ("reportagens recentes de veículos reconhecidos e comunicados oficiais, com data", "recent reporting from established outlets and official statements, dated"),
    }
    chosen = [prefer[i][0 if pt else 1] for i in intents if i in prefer][:2] or [
        "fontes primárias e páginas que respondam diretamente" if pt else "primary sources and pages that answer directly"]
    if pt:
        text = f"Encontrar páginas que respondam a: {query}. Priorizar {'; '.join(chosen)}. Preferir conteúdo brasileiro em português quando o tema for do Brasil. Evitar páginas genéricas, agregadores e texto de SEO."
        return text + (f" Hoje é {today.isoformat()}; dar preferência ao mais recente." if fresh else "")
    text = f"Find pages that answer: {query}. Rank first {'; '.join(chosen)}. Avoid generic pages, aggregators and SEO filler."
    return text + (f" Today is {today.isoformat()}; prefer the most recent." if fresh else "")


def make_plan(raw: str, *, limit: int = 5, depth: str = "auto", variants: list[str] | None = None, after: str | None = None,
              domains: list[str] | None = None, today: dt.date | None = None) -> Plan:
    today = today or dt.date.today()
    query, include, exclude, phrases = _operators(raw.strip())
    include = list(dict.fromkeys([*include, *(domains or [])]))
    lang = detect_lang(query)
    scores = {name: len(regex.findall(query)) for name, regex in _INTENT_RE.items()}
    intents = [name for name, n in sorted(scores.items(), key=lambda kv: -kv[1]) if n]
    fresh = bool(after or scores["news"] or _FRESH.search(query) or re.search(rf"\b({today.year}|{today.year - 1})\b", query))
    navigational = bool(_NAVIGATIONAL.search(query))
    words = content_words(query, lang)
    if depth in TIERS:
        tier = depth
    elif navigational or (len(words) <= 2 and not intents and limit <= 5):
        tier = "quick"
    elif limit > 20 or (_DEEP.search(query) and len(words) >= 6):
        tier = "deep"
    else:
        tier = "standard"

    providers = list(CORE)
    if tier != "quick":
        providers += ["searxng", "tinyfish", "tavily", "brave"]
        if not include:
            if "academic" in intents or "medical" in intents:
                providers += ["openalex", "semanticscholar"]
            if "medical" in intents and lang != "pt":
                providers.append("europepmc")
            if "news" in intents or (fresh and "tech" not in intents):
                providers.append("searxng_news")
        if tier == "deep" and not include:
            if "tech" in intents:
                providers += ["stackexchange", "github"]
            if "academic" in intents and "tech" in intents:
                providers.append("arxiv")
            providers.append("wikipedia")
    official: list[str] = []
    if tier != "quick" and not include:
        for intent in intents:
            official = OFFICIAL_DOMAINS.get(f"{intent}:{lang}", [])
            if official:
                break
    own = [v.strip() for v in variants or [] if v and v.strip()]
    phrasings = own or (expand(query, lang, intents, today, fresh) if tier != "quick" else [])
    return Plan(raw, query, lang, intents, tier, list(dict.fromkeys(providers)), phrasings[: 6 if own else 3],
                objective(query, lang, intents, fresh, today), after, fresh, include, exclude, phrases, official, navigational, bool(own))

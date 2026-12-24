"""Source typing and trust priors by host. Priors nudge ranking; relevance still decides."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_SECOND_LEVEL = {"com", "org", "net", "gov", "edu", "jus", "leg", "mp", "def", "mil", "ac", "co", "adv", "blog", "art", "eco", "ind", "tv", "inf", "eng", "med"}

_PRESS = set("""agenciabrasil.ebc.com.br g1.globo.com oglobo.globo.com valor.globo.com folha.uol.com.br estadao.com.br cnnbrasil.com.br uol.com.br
bbc.com bbc.co.uk reuters.com apnews.com nytimes.com theguardian.com washingtonpost.com ft.com wsj.com economist.com bloomberg.com elpais.com dw.com
poder360.com.br nexojornal.com.br gazetadopovo.com.br correiobraziliense.com.br metropoles.com veja.abril.com.br exame.com infomoney.com.br aljazeera.com
theverge.com arstechnica.com techcrunch.com wired.com npr.org lemonde.fr cnbc.com axios.com politico.com piaui.folha.uol.com.br""".split())
_LEGAL_PRESS = set("conjur.com.br migalhas.com.br jota.info dizerodireito.com.br buscadordizerodireito.com.br ibdfam.org.br ibccrim.org.br".split())
_SCHOLARLY = set("""doi.org arxiv.org scielo.br scielo.org nature.com science.org thelancet.com nejm.org bmj.com jamanetwork.com cell.com pnas.org plos.org
journals.plos.org frontiersin.org mdpi.com sciencedirect.com springer.com link.springer.com wiley.com onlinelibrary.wiley.com tandfonline.com oup.com
academic.oup.com cambridge.org ieee.org ieeexplore.ieee.org acm.org dl.acm.org aclanthology.org openreview.net pubmed.ncbi.nlm.nih.gov
pmc.ncbi.nlm.nih.gov europepmc.org biorxiv.org medrxiv.org semanticscholar.org ssrn.com redalyc.org bvsalud.org cochranelibrary.com jmlr.org""".split())
_REFERENCE = set("wikipedia.org britannica.com stackoverflow.com stackexchange.com github.com gitlab.com developer.mozilla.org readthedocs.io".split())
_INSTITUTION = set("who.int paho.org un.org oecd.org worldbank.org imf.org europa.eu unesco.org fiocruz.br oab.org.br ibge.gov.br w3.org ietf.org rfc-editor.org iso.org".split())
_LOW = set("""pinterest.com quora.com scribd.com passeidireto.com docsity.com brainly.com.br studocu.com slideshare.net answers.com ehow.com tiktok.com
facebook.com instagram.com monografias.com brasilescola.uol.com.br coursehero.com chegg.com issuu.com kwai.com threads.net threads.com""".split())
_FORUM = set("reddit.com news.ycombinator.com medium.com dev.to substack.com blogspot.com wordpress.com tabnews.com.br youtube.com x.com twitter.com linkedin.com jusbrasil.com.br".split())


def host_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return re.sub(r"^(www\d?|m|amp|mobile)\.", "", host)


def site_of(url: str) -> str:
    """Registrable domain (approximation that covers .com.br, .gov.br, .co.uk ...)."""
    parts = host_of(url).split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in _SECOND_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _in(host: str, names: set[str]) -> bool:
    parts = host.split(".")
    return any(".".join(parts[i:]) in names for i in range(len(parts)))


def classify(url: str, scholarly: bool = False, subjects: set[str] = frozenset()) -> tuple[str, float]:
    """``(source_type, prior 0..1)`` for a URL. *subjects* are the query's own words: a project's
    own site (sqlite → sqlite.org) is the primary source for questions about it."""
    host = host_of(url)
    path = urlsplit(url).path.lower()
    label = site_of(url).split(".")[0]
    if len(label) >= 4 and label in subjects and re.search(r"\.(org|io|dev|com)$", host):
        return "documentation", 0.88
    if _in(host, _LOW):
        return "low", 0.15
    if re.search(r"\.(jus|leg|mp|gov|def|mil)\.[a-z]{2}$|\.(gov|mil)$|\.gouv\.fr$|\.gob\.[a-z]{2}$|^gov\.br$|(^|\.)europa\.eu$", host):
        return "official", 0.95
    if scholarly or _in(host, _SCHOLARLY):
        return "scholarly", 0.9
    if _in(host, _INSTITUTION):
        return "institution", 0.88
    if re.search(r"\.edu(\.[a-z]{2})?$|\.ac\.[a-z]{2}$|(^|\.)(usp|unicamp|unesp|ufrj|ufmg|ufsc|ufrgs|unb|ufpr|ufba|ufpe|ufc|puc\w*|fgv|unifesp|uerj|uff|ufscar)\.br$", host):
        return "academic", 0.82
    if _in(host, _LEGAL_PRESS):
        return "specialist press", 0.75
    if _in(host, _PRESS):
        return "press", 0.72
    if re.match(r"(docs?|developers?|api|learn|support|help)\.", host) or re.search(r"/(docs|documentation|reference|manual)(/|$)", path):
        return "documentation", 0.78
    if _in(host, _REFERENCE):
        return "reference", 0.68
    if _in(host, _FORUM):
        return "community", 0.42
    return "other", 0.5


PRIMARY_TYPES = {"official", "scholarly", "institution", "documentation"}

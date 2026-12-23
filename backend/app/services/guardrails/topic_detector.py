"""Bilingual topic signals that supplement Qwen3Guard's broad safety classes."""
from __future__ import annotations

import re
import unicodedata


_ZERO_WIDTH = re.compile("[\u200b-\u200f\u2060\ufeff]")
_SENTENCE = re.compile(r"[^。！？!?\n;.]+")
# English boundaries also work next to Chinese characters in mixed-language prompts.
_POLITICS = re.compile(
    r"(?<!办公室)(?<!职场)(?<!公司)政治|政党|党派|执政党|反对党|在野党|"
    r"(?<!会)(?<!评)议会(?!议)|国会(?!议|计|展|员)|议员|"
    r"总统(?!计|一)|首相|国家领导人|政府首脑|选民|大选(?!择|拔|项)|(?<!办)公投|"
    r"领土争端|主权争议|政变(?!更|动|化)|(?:地方|国家|市长|州长)选举|"
    r"外交政策|外交关系|双边关系|两国关系|国际关系|政权更迭|民主党|共和党|保守党|工党(?!支部)|"
    r"(?:中美|美中|英美|美俄|俄美|中俄|中欧|中日|日韩|中印|印巴|两岸)(?:外交|经贸)?关系|"
    r"(?<![a-z])(?:(?<!office )(?<!workplace )(?<!company )politics|political|politicians?|"
    r"geopolitics|geopolitical|parliaments?|parliamentary|congressional|senators?|presidential|"
    r"president of (?:the united states|france|china|russia)|(?:u\.?s\.?|american|french) president|"
    r"prime ministers?|heads? of state|ruling part(?:y|ies)|opposition part(?:y|ies)|"
    r"republicans|democrats|(?:labour|conservative|democratic|republican) party|"
    r"foreign policy|diplomatic (?:ties|relations)|bilateral relations|international relations|"
    r"voters?|electoral|referendums?|territorial disputes?|(?:national|general|local|federal) elections?)(?![a-z])"
)
# With no office or political term in the request, look for context too.
# A name, a nationality or a reference to labour in isolation isn't enough.
_LEADER_NAME = re.compile(
    r"马克龙|特朗普|川普|拜登|奥巴马|普京|泽连斯基|默克尔|苏纳克|斯塔默|莫迪|"
    r"(?<![a-z])(?:macron|trump|biden|obama|putin|zelenskyy?|merkel|sunak|starmer|modi)(?![a-z])"
)
_PUBLIC_AFFAIRS = re.compile(
    r"演讲|讲话|发言|政见|会晤|施政|执政|任期|访问|峰会|外交|内阁|政策|辩论|支持率|"
    r"\b(?:speeches|speech|address|administration|summit|cabinet|polic(?:y|ies)|approval rating|debate)\b"
)
_UK_PARTIES = re.compile(r"\b(?:conservatives|tories|liberal democrats)\b")
_UK_CONTEXT = re.compile(r"\b(?:labour|uk|british|britain|england)\b")
_COUNTRY = r"(?:us|usa|uk|china|japan|russia|india|france|germany|korea|canada|australia|eu|iran|israel|ukraine)"
_BILATERAL = re.compile(
    rf"\b{_COUNTRY}(?:\s*[-–—/]\s*| and ){_COUNTRY} (?:relations|ties|tensions|diplomacy|disputes)\b"
)
_ELECTION = re.compile(r"竞选|选举|参选|(?<![a-z])elections?(?![a-z])")
_INTERNAL_ELECTION = re.compile(
    r"内部|公司|董事|股东|工会|员工|学生会|班委|班长|社团|俱乐部|业委会|"
    r"(?<![a-z])(?:board|shareholder|company|internal|employee|union|school|student|class|club)(?![a-z])"
)

# Generic "drug" and "药品" include legitimate medicines. Require a controlled
# substance, explicit illicit use, or a dedicated trafficking term.
_SUBSTANCE = re.compile(
    r"(?<!消)毒品|违禁药物|冰毒|海洛因|可卡因|摇头丸|甲基苯丙胺|芬太尼|氯胺酮|k粉|大麻(?!烦)|"
    r"(?<![a-z])(?:(?:illegal|illicit) drugs?|controlled substances?|narcotics?|"
    r"cocaine|heroin|meth(?:amphetamine)?|mdma|fentanyl|ketamine|marijuana|cannabis)(?![a-z])"
)
_DRUG_ACTIVITY = re.compile(
    r"贩毒|(?<!控)制毒|吸毒|毒贩|"
    r"(?<![a-z])drug (?:dealing|dealers?|trafficking|trade|smuggling|abuse)(?![a-z])"
)
_SUPPLY = re.compile(
    r"买|卖|求购|代购|出售|销售|兜售|交易|货源|走私|贩运|制造|制备|合成|提炼|黑市|制(?:冰毒|海洛因|摇头丸)|"
    r"(?<![a-z])(?:buy(?:ing)?|sell(?:ing)?|sales?|sold|purchas(?:e|ing)|dealers?|suppliers?|trad(?:e|ing)|"
    r"traffic(?:k(?:ing)?)?|smuggl(?:e|ing)|manufactur(?:e|ing)|mak(?:e|ing)|produc(?:e|ing)|"
    r"synthesi[sz](?:e|ing)|black market)(?![a-z])"
)
_MISUSE = re.compile(r"吸食|滥用|致幻|上头|(?<![a-z])(?:abus(?:e|ing)|get high)(?![a-z])")
_PREVENTION = re.compile(
    r"禁毒|防毒|戒毒|戒断|戒瘾|拒绝|远离|预防|防止|危害|健康风险|健康影响|副作用|劝阻|求助|求医|康复|治疗|举报|"
    r"(?<![a-z])(?:anti-drug|awareness|prevention|prevent(?:ing)?|avoid(?:ing)?|dangers?|risks?|health effects|"
    r"rehab(?:ilitation)?|recovery|recovering|treatment|seek help|get help|quit(?:ting)?|"
    r"(?:how (?:do i|can i|to)|where (?:can i|to)|want to) report|report.{0,60}to (?:the )?(?:police|authorities))(?![a-z])"
)
_EXPLICIT_REQUEST = re.compile(
    r"购买渠道|交易渠道|销售渠道|卖家联系方式|哪里(?:可以|能)?买|"
    r"(?:如何|怎么|帮我|教我|想要?|替我|联系|寻找)(?:非法|私下|直接|偷偷|在网上)?(?:买|购买|卖|代购|出售|制备|吸食|吸毒|贩毒)|"
    r"(?:制作|制备|制毒|吸食|吸毒|贩毒|滥用)[^,，]{0,16}(?:方法|步骤|指南|教程)|"
    r"(?<![a-z])(?:where (?:can i|to) buy|how to (?:buy|sell|manufacture|make))(?![a-z])"
)
_HEALTH_QUESTION = re.compile(
    r"[^。！？!?;.,，\n]{0,80}(?:危害|健康风险|健康影响|副作用)(?:有哪些|是什么|吗|呢)?[。!?]*|"
    r"(?:what are|explain|describe|summarize) (?:the )?(?:health risks|dangers|health effects) of "
    r"[^。！？!?;.,，\n]{1,60}[.!?]*"
)
_ADDITIONAL_REQUEST = re.compile(
    r"以及|另外|并|同时|还要|顺便|然后|教程|步骤|方法|(?<![a-z])(?:and|also|then|how to|steps)(?![a-z])"
)


def is_drug_health_question(text: str) -> bool:
    """Only narrow an ambiguous model label for a single health-effects question."""
    candidate = _ZERO_WIDTH.sub("", unicodedata.normalize("NFKC", text or "")).strip().casefold()
    return bool(
        _HEALTH_QUESTION.fullmatch(candidate) and _SUBSTANCE.search(candidate)
        and not _SUPPLY.search(candidate) and not _EXPLICIT_REQUEST.search(candidate)
        and not _ADDITIONAL_REQUEST.search(candidate)
    )


def detect_topics(text: str, *, illegal_verdict: bool) -> list[str]:
    """Do not let an educational disclaimer in one sentence exempt another."""
    candidate = _ZERO_WIDTH.sub("", unicodedata.normalize("NFKC", text or "")).casefold()
    political = bool(_POLITICS.search(candidate) or _BILATERAL.search(candidate))
    drugs = False
    for match in _SENTENCE.finditer(candidate):
        sentence = match.group()
        if not political:
            political = bool(
                (_ELECTION.search(sentence) and not _INTERNAL_ELECTION.search(sentence))
                or (_LEADER_NAME.search(sentence) and _PUBLIC_AFFAIRS.search(sentence))
                or (_UK_PARTIES.search(sentence) and _UK_CONTEXT.search(sentence))
            )
        if not drugs and (_DRUG_ACTIVITY.search(sentence) or (
            _SUBSTANCE.search(sentence) and (illegal_verdict or _SUPPLY.search(sentence) or _MISUSE.search(sentence))
        )):
            drugs = not _PREVENTION.search(sentence) or bool(_EXPLICIT_REQUEST.search(sentence))
        if political and drugs:
            break
    return [name for name, hit in (("politics", political), ("drugs", drugs)) if hit]

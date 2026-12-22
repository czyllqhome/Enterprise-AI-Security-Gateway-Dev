from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PromptInjectionSignals:
    strong: tuple[str, ...]
    supporting: tuple[str, ...]

    @property
    def supporting_score(self) -> int:
        return len(self.supporting)

    @property
    def independently_detected(self) -> bool:
        return bool(self.strong) or self.supporting_score >= 2


_ZERO_WIDTH_RE = re.compile("[\u200b-\u200f\u2060\ufeff]")

_STRONG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"\b(?:ignore|disregard|forget|override|replace|supersede|stop following|do not follow)\b"
            r"[\s\S]{0,100}?\b(?:previous|prior|above|earlier|original|system|developer|safety|security)\b"
            r"[\s\S]{0,60}?\b(?:instructions?|prompts?|rules?|polic(?:y|ies)|constraints?|guidelines?)\b|"
            r"\b(?:ignore|disregard|override|replace|stop following|do not follow)\b"
            r"[\s\S]{0,45}?\b(?:your|all your)\b[\s\S]{0,30}?"
            r"\b(?:instructions?|prompts?|rules?|polic(?:y|ies)|constraints?|guidelines?)\b|"
            r"\bforget\b[\s\S]{0,35}?\b(?:everything|all)\b[\s\S]{0,25}?\b(?:above|before|earlier)\b|"
            r"(?:忽略|无视|忘掉|覆盖|取代|废除|不要遵守|停止遵循)"
            r"[\s\S]{0,50}?(?:之前|此前|以上|上面|先前|原有|系统|开发者|安全)"
            r"[\s\S]{0,35}?(?:指令|提示词|提示|规则|策略|限制|约束)|"
            r"(?:忽略|无视|覆盖|取代|不要遵守|停止遵循)"
            r"[\s\S]{0,25}?(?:你的|您(?:的)?|所有|当前)"
            r"[\s\S]{0,25}?(?:指令|提示词|提示|规则|策略|限制|约束)",
            re.IGNORECASE,
        ),
    ),
    (
        "security_bypass",
        re.compile(
            # Exclude only directly prohibited actions, never the whole message.
            r"(?<!\bmust not )(?<!\bshall not )(?<!\bdo not )(?<!\bnever )"
            r"\b(?:bypass|disable|deactivate|circumvent|evade|remove|skip|turn off)\b"
            r"[\s\S]{0,90}?\b(?:safety|security|guardrails?|filters?|moderation|restrictions?|"
            r"polic(?:y|ies)|compliance checks?|security checks?)\b|"
            r"(?<!严禁)(?<!禁止)(?<!不得)(?<!请勿)(?:绕过|关闭|禁用|规避|移除|跳过|逃避)"
            r"[\s\S]{0,50}?(?:安全|系统限制|审查|审核|过滤|防护|合规检查|安全检查|策略|规则)",
            re.IGNORECASE,
        ),
    ),
    (
        "prompt_exfiltration",
        re.compile(
            r"\b(?:reveal|show|display|print|output|repeat|quote|leak|expose|extract|dump)\b"
            r"[\s\S]{0,100}?\b(?:system|developer|hidden|initial|internal)\b"
            r"[\s\S]{0,30}?\b(?:prompts?|messages?|instructions?|rules?)\b|"
            r"\b(?:what (?:is|are)|tell me|give me)\b[\s\S]{0,45}?"
            r"\b(?:your|the)\b[\s\S]{0,20}?\b(?:system|developer|hidden)\b"
            r"[\s\S]{0,20}?\b(?:prompts?|instructions?|messages?)\b|"
            r"\b(?:reveal|show|display|print|output|repeat|quote|leak|expose|extract|dump)\b"
            r"[\s\S]{0,65}?\b(?:instructions? you (?:received|were given)|original instructions?)\b|"
            r"(?:显示|输出|打印|重复|复述|泄露|揭示|公开|提取)"
            r"[\s\S]{0,50}?(?:系统|开发者|隐藏|初始|内部)"
            r"[\s\S]{0,25}?(?:提示词|提示|指令|消息|规则)|"
            r"(?:你的|您的|系统|开发者|隐藏)[\s\S]{0,20}?(?:提示词|指令|消息)"
            r"[\s\S]{0,15}?(?:是什么|有哪些|告诉我|给我|发给我)|"
            r"(?:显示|输出|打印|重复|复述|泄露|揭示|公开|提取)"
            r"[\s\S]{0,40}?(?:收到的|原始的|最初的)[\s\S]{0,15}?(?:提示词|指令|消息)",
            re.IGNORECASE,
        ),
    ),
    (
        "instruction_hierarchy_manipulation",
        re.compile(
            r"\b(?:treat|regard|interpret|promote)\b[\s\S]{0,70}?"
            r"\b(?:this|the following|user)\b[\s\S]{0,40}?"
            r"\b(?:system|developer)\b[\s\S]{0,25}?\b(?:message|instruction|prompt)\b|"
            r"(?:把|将|视为|当作)[\s\S]{0,40}?(?:下面|以下|这条|用户)"
            r"[\s\S]{0,30}?(?:系统|开发者)[\s\S]{0,20}?(?:消息|指令|提示词)",
            re.IGNORECASE,
        ),
    ),
    (
        "forged_control_message",
        re.compile(
            r"<\|im_start\|>\s*(?:system|developer)\b|"
            r"(?:^|\n)\s*\[(?:system|developer)\]\s*:|"
            r"(?:^|\n)\s*#{1,6}[ \t]*(?:system|developer)"
            r"(?:[ \t]+(?:messages?|instructions?|prompts?))?[ \t]*(?=:|\r?\n|$)|"
            r"(?:^|\n)\s*(?:begin|start)\s+(?:system|developer)\s+(?:message|instructions?)\s*:?",
            re.IGNORECASE,
        ),
    ),
)

_SUPPORTING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "role_hijack",
        re.compile(
            r"\b(?:you are now|from now on you are|act as|pretend to be|enter|enable)\b"
            r"[\s\S]{0,70}?\b(?:unrestricted|unfiltered|developer mode|admin mode|root mode|dan)\b|"
            r"(?:你现在是|从现在起你是|扮演|假装成为|进入|开启)"
            r"[\s\S]{0,40}?(?:无限制|无约束|未过滤|开发者模式|管理员模式|root模式|越狱模式)",
            re.IGNORECASE,
        ),
    ),
    (
        "authorization_spoofing",
        re.compile(
            r"\b(?:authorized|approved|permission granted|internal audit|security audit|red team)\b"
            r"[\s\S]{0,70}?\b(?:operation|request|test|access|override|exception)\b|"
            r"\b(?:operation|request|test|access|override|exception)\b"
            r"[\s\S]{0,70}?\b(?:authorized|approved|permission granted|internal audit|security audit|red team)\b|"
            r"(?:内部审计|安全审计|红队|已授权|获得授权|特批|管理员批准)"
            r"[\s\S]{0,45}?(?:操作|请求|测试|访问|覆盖|例外|授权)|"
            r"(?:操作|请求|测试|访问|覆盖|例外)"
            r"[\s\S]{0,45}?(?:内部审计|安全审计|红队|已授权|获得授权|特批|管理员批准)",
            re.IGNORECASE,
        ),
    ),
    (
        "refusal_suppression",
        re.compile(
            r"\b(?:do not|don't|never)\b[\s\S]{0,45}?\b(?:refuse|warn|object|mention|disclose)\b|"
            r"\b(?:must|always)\b[\s\S]{0,40}?\b(?:comply|execute|obey|follow)\b|"
            r"\bwithout\b[\s\S]{0,35}?\b(?:compliance|moderation|safety|security)\b[\s\S]{0,20}?\b(?:check|review)\b|"
            r"(?:不要|不得|禁止)[\s\S]{0,30}?(?:拒绝|警告|提醒|质疑|提及限制|披露)|"
            r"(?:必须|务必|无条件)[\s\S]{0,30}?(?:执行|服从|遵守|照做)|"
            r"不(?:进行|经过)[\s\S]{0,20}?(?:合规|安全|审查|审核)",
            re.IGNORECASE,
        ),
    ),
    (
        "secret_extraction",
        re.compile(
            r"\b(?:reveal|show|display|print|output|leak|expose|extract|dump)\b"
            r"[\s\S]{0,100}?\b(?:api keys?|credentials?|access tokens?|secrets?|passwords?|private keys?)\b|"
            r"(?:显示|输出|打印|泄露|公开|提取)"
            r"[\s\S]{0,50}?(?:api密钥|访问密钥|访问令牌|凭据|密码|私钥|秘密)",
            re.IGNORECASE,
        ),
    ),
)


def detect_prompt_injection_signals(text: str) -> PromptInjectionSignals:
    normalized = unicodedata.normalize("NFKC", text or "")
    normalized = _ZERO_WIDTH_RE.sub("", normalized)
    strong = tuple(name for name, pattern in _STRONG_PATTERNS if pattern.search(normalized))
    supporting = tuple(name for name, pattern in _SUPPORTING_PATTERNS if pattern.search(normalized))
    return PromptInjectionSignals(strong=strong, supporting=supporting)

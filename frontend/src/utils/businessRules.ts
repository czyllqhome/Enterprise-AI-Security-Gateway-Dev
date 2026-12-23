import type { CustomBusinessRule } from "../api/types";

export const businessKey = (text: string) => text.normalize("NFKC").toLowerCase();
const invalid = (text: string) => /[\p{C}\p{Zl}\p{Zp}]/u.test(text);

export function cleanBusinessRules(rules: CustomBusinessRule[]) {
  return rules.map(({ name, keywords, enabled }) => ({
    name: name.trim(), keywords: keywords.map((word) => word.trim()).filter(Boolean), enabled,
  }));
}

export function businessProblem(rules: CustomBusinessRule[], maxNameLength = 40) {
  const names = new Set<string>();
  for (const [index, rule] of rules.entries()) {
    const issue = (text: string) => ({ index, message: "第 " + (index + 1) + " 条规则" + text });
    if (!rule.name || rule.name.includes(":") || invalid(rule.name)) return issue("需填写有效名称，不能含英文冒号。");
    if ([...rule.name].length > maxNameLength) return issue("名称最多 " + maxNameLength + " 字。");
    if (names.has(businessKey(rule.name))) return issue("名称重复，请更换名称。");
    names.add(businessKey(rule.name));
    const problem = keywordProblem(rule.keywords);
    if (problem) return issue(problem);
  }
}

function keywordProblem(words: string[]) {
  if (!words.length || words.length > 12) return "需填写 1 至 12 个关键词。";
  if (words.some((word) => [...word].length > 64 || invalid(word))) return "的关键词须为可见文字，每个最多 64 字。";
  if (new Set(words.map(businessKey)).size !== words.length) return "中有重复的关键词。";
}

// A keyword is a single line. Quoted CSV cells can contain commas and doubled quotes.
function csvKeywords(line: string) {
  const cells: string[] = [];
  const field = /(?:[ \t]*"((?:[^"]|"")*)"[ \t]*|([^",，]*))(?:[,，]|$)/y;
  while (field.lastIndex < line.length) {
    const match = field.exec(line);
    if (!match) throw new Error("CSV 格式有误，请检查引号和分隔符。");
    cells.push(match[1] === undefined ? match[2] : match[1].replace(/""/g, '"'));
  }
  return cells;
}

export function mergeBusinessKeywords(existing: string[], text: string, csv: boolean) {
  const lines = text.split(/\r\n?|\n/);
  const words = (csv ? lines.flatMap(csvKeywords) : lines).map(word => word.trim()).filter(Boolean);
  if (!words.length) throw new Error("文件中没有关键词。");
  const seen = new Set(existing.map(businessKey));
  const keywords = [...existing];
  for (const word of words) {
    const normalized = businessKey(word);
    if (seen.has(normalized)) continue;
    seen.add(normalized);
    keywords.push(word);
  }
  if (keywords.length > 12) throw new Error(`合并后共 ${keywords.length} 个关键词，每条规则最多 12 个。请拆分后再导入。`);
  const problem = keywordProblem(keywords);
  if (problem) throw new Error("当前规则" + problem);
  const added = keywords.length - existing.length;
  return { keywords, added, skipped: words.length - added };
}

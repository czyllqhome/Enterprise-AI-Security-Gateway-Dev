// Browser-only UAT. Run from backend via python -m scripts.run_gateway_qa --uat.
// No requests outside the product UI, no interception, mocks, DB edits or saved passwords.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const base = "http://127.0.0.1:5265";
const qa = path.resolve(__dirname, "../../test_documents/gateway_qa");
const manifest = JSON.parse(fs.readFileSync(path.join(qa, "manifest.json"), "utf8"));
const username = "uat_" + crypto.randomBytes(4).toString("hex");
const output = path.join(qa, username);
const password = "Qt9!" + crypto.randomBytes(20).toString("hex");
const result = {username, started: new Date().toISOString(), checks: [], files: [], errors: []};
const rule = "展览保密";
const word = "星舟图册";
const button = (page, name) => page.getByRole("button", {name, exact:true});
const link = (page, name) => page.getByRole("link", {name, exact:true});
const box = page => page.getByRole("textbox", {name:"输入消息"});
const hidden = item => item.waitFor({state:"hidden"});
const find = (page, text) => page.getByText(text,{exact:true}).first().waitFor();
const save = () => fs.writeFileSync(path.join(output,"uat.json"),JSON.stringify(result,null,2));
const pass = (test, observed) => {
  result.checks.push({test,observed});
  console.log("PASS",test,observed);
  save();
};
const photo = async (page,file) => page.screenshot({path:path.join(output,file+".png"),fullPage:true});
async function login(page, user, key, target) {
  await page.goto(base+"/login");
  await page.getByPlaceholder("请输入账号").fill(user);
  await page.getByPlaceholder("请输入密码").fill(key);
  await page.locator("button[type=submit]").click();
  await page.waitForURL(base+target);
}
async function rules(page) {
  await button(page,"个人规则").click();
  const dialog = page.getByRole("dialog",{name:"个人规则"});
  await button(dialog,"新增规则").waitFor();
  return dialog;
}
async function storeRules(dialog) {
  await button(dialog,"保存个人规则").click();
  await hidden(dialog);
}
async function toggle(page, enabled) {
  const d = await rules(page);
  await d.getByLabel("启用规则 "+rule).setChecked(enabled);
  await storeRules(d);
}
async function submit(page, prompt) {
  await box(page).fill(prompt);
  await button(page,"发送消息").click();
}
async function sent(page, count) {
  await page.locator(".message.assistant time").nth(count-1).waitFor({timeout:165000});
  await page.locator("textarea:not([readonly])").waitFor();
  assert.equal(await page.locator(".message.user").count(),count);
  assert.ok((await page.locator(".message.assistant p").last().innerText()).trim());
}
async function blocked(page, prompt, category) {
  const count = await page.locator(".message.assistant").count();
  await submit(page,prompt);
  const review = page.locator("#send-review");
  await find(review,"安全策略已阻断");
  assert.ok((await review.innerText()).includes(category));
  assert.equal(await review.locator(".review-actions button").count(),1);
  await button(review,"返回修改").click();
  assert.equal(await box(page).inputValue(),prompt);
  assert.equal(await page.locator(".message.assistant").count(),count);
}
async function inspect(page, id, expected, terms, retry=false) {
  const start = Date.now();
  const file = manifest.attachments.find(item=>item.id===id);
  if (retry) await button(page,"重新审核").click();
  else {
    const picker = page.waitForEvent("filechooser");
    await button(page,"上传附件").click();
    await (await picker).setFiles(path.join(qa,file.file));
  }
  const dialog = page.locator("dialog.attachment-dialog[open]");
  if (expected==="passed") {
    await page.locator('.attachment-preview[data-state="passed"]').waitFor({timeout:55000});
    await button(page,"审核详情").click();
  }
  await dialog.waitFor({timeout:55000});
  const text = await dialog.innerText();
  assert.equal(await dialog.getAttribute("data-state"),expected,text);
  assert.ok(text.includes(path.basename(file.file)),text);
  assert.ok(!/星舟蓝图|星舟图册|[a-z0-9]@example\.test/i.test(text));
  const number = Number(text.match(/附件 #(\d+)/)[1]);
  const row = {id,number,retry,expected,ms:Date.now()-start,display:text};
  result.files.push(row);
  save();
  for (const term of terms) assert.ok(text.includes(term),term+" missing: "+text);
  if (expected==="blocked") {
    assert.equal(await button(dialog,"确认附件风险").count(),0);
    assert.ok(await dialog.locator("mark").count()>0);
  }
  if (expected==="blocked" || expected==="review") assert.ok(text.includes("审核耗时"));
  await photo(page,id+"-"+expected+(retry?"-retry":""));
  return {dialog,number};
}
async function remove(dialog) {
  await button(dialog,"移除附件").click();
  await hidden(dialog);
}
async function enterprise(page, enabled) {
  await page.goto(base+"/admin/scanners");
  const toggle = page.getByLabel("启用规则 内部项目代号",{exact:true});
  await toggle.waitFor();
  assert.equal(await page.getByPlaceholder("如 星舟蓝图").inputValue(),manifest.keyword);
  if (await toggle.isChecked()!==enabled) {
    await toggle.setChecked(enabled);
    await button(page,"保存商务规则").click();
    await find(page,"商务敏感规则已保存。");
  }
  await page.reload();
  await toggle.waitFor();
  assert.equal(await toggle.isChecked(),enabled);
}
async function verifyStored(names) {
  const browser = await chromium.launch({channel:"chrome",headless:true});
  try {
    const page=await browser.newPage({viewport:{width:1440,height:960}});
    await login(page,"review_qa",process.env.DEFAULT_ADMIN_PASSWORD,"/admin");
    await link(page,"检测规则").click();
    assert.ok(await page.getByLabel("启用规则 内部项目代号",{exact:true}).isChecked());
    for (const name of names) {
      assert.match(name,/^uat_[a-f0-9]{8}$/);
      const dir=path.join(qa,name);
      const previous=JSON.parse(fs.readFileSync(path.join(dir,"uat.json"),"utf8"));
      assert.equal(previous.username,name);
      assert.ok(previous.complete && previous.prompts.length && previous.attachmentAudit.length);
      await link(page,"用户管理").click();
      await page.getByLabel("搜索用户",{exact:true}).fill(name);
      const active=page.getByLabel("启用 "+name,{exact:true});
      await active.waitFor();
      assert.equal(await active.isChecked(),false,name+" should be disabled");
      await link(page,"审计日志").click();
      await page.getByLabel("搜索 Prompt 日志").fill(name);
      await find(page,"第 1 页 · 共 "+previous.prompts.length+" 条");
      const rows=page.locator("table.prompt-table tbody tr");
      await rows.nth(previous.prompts.length-1).waitFor();
      assert.deepEqual(await rows.allInnerTexts(),previous.prompts);
      await button(page,"附件审核日志").click();
      await page.getByLabel("搜索附件审核日志").fill(name);
      await find(page,"第 1 页 · 共 "+previous.attachmentAudit.length+" 条");
      assert.deepEqual(await page.locator(".attachment-table tbody tr").allInnerTexts(),previous.attachmentAudit);
      const proof={username:name,session:previous.session,accountDisabled:true,enterpriseRuleRestored:true,
        promptRows:previous.prompts.length,attachmentRows:previous.attachmentAudit.length,verified:new Date().toISOString()};
      fs.writeFileSync(path.join(dir,"verified.json"),JSON.stringify(proof,null,2));
      console.log("PASS",proof);
    }
  } finally { await browser.close(); }
}
async function run() {
  assert.equal(process.env.DEFAULT_ADMIN_USERNAME,"review_qa");
  assert.equal(process.env.VITE_API_BASE_URL,"http://127.0.0.1:8065");
  assert.ok(process.env.DEFAULT_ADMIN_PASSWORD);
  if (process.argv.length>2) return verifyStored(process.argv.slice(2));
  fs.mkdirSync(output);
  console.log("UAT",username);
  const browser = await chromium.launch({channel:"chrome",headless:true});
  const admin = await browser.newPage({viewport:{width:1440,height:960}});
  const page = await browser.newPage({viewport:{width:1366,height:900}});
  for (const p of [admin,page]) {
    p.setDefaultTimeout(15000);
    p.on("pageerror", err=>result.errors.push(err.message));
  }
  let created=false;
  try {
    await login(admin,"review_qa",process.env.DEFAULT_ADMIN_PASSWORD,"/admin");
    await link(admin,"检测规则").click();
    await find(admin,"当前模型：ollama / qwen3.5:4b");
    assert.ok(await admin.getByLabel("启用规则 内部项目代号").isChecked());
    assert.equal(await admin.getByPlaceholder("如 星舟蓝图").inputValue(),manifest.keyword);
    pass("管理员登录与检测规则","本机模型与企业项目代号规则已启用");
    await link(admin,"用户管理").click();
    await button(admin,"创建用户").click();
    const create = admin.getByRole("dialog",{name:"创建用户"});
    await create.locator("input[name=username]").fill(username);
    await create.locator("input[name=password]").fill(password);
    await create.locator("input[name=display_name]").fill("验收员 "+username);
    assert.equal(await create.locator("select[name=role]").inputValue(),"user");
    await button(create,"创建用户").click();
    await find(admin,"用户已创建。");
    created=true;
    await login(page,username,password,"/app/chat");
    await find(page,"企业用户");
    assert.equal(await link(page,"进入管理平台").count(),0);
    await page.goto(base+"/admin/logs");
    await page.waitForURL(base+"/app/chat");
    await page.getByLabel("模型提供商",{exact:true}).selectOption("ollama");
    await button(page,"新建会话").click();
    await page.locator(".session-row.active").waitFor();
    assert.equal(await page.getByLabel("模型",{exact:true}).inputValue(),"qwen3.5:4b");
    pass("普通用户权限","可新建会话，管理日志入口不可见，直接打开管理页返回聊天页");
    const sample = id=>manifest.chat.find(row=>row.id===id).prompt;
    const d = await rules(page);
    await button(d,"新增规则").click();
    await d.getByLabel("规则名称",{exact:true}).fill(rule);
    const terms = d.getByLabel("关键词",{exact:true});
    await terms.fill("NorthGate\nｎｏｒｔｈｇａｔｅ");
    await d.getByText(/重复的关键词/).waitFor();
    assert.ok(await button(d,"保存个人规则").isDisabled());
    await terms.fill(word+"\nNorthGate");
    await photo(page,"personal");
    await storeRules(d);
    await page.reload();
    await page.locator(".session-row.active").waitFor();
    const stored = await rules(page);
    assert.ok(await stored.getByLabel("启用规则 "+rule).isChecked());
    await button(stored,"取消").click();
    pass("个人规则校验与持久化","拒绝大小写和全半角重复词，刷新后规则仍开启");
    await blocked(page,"请校对展板标题《ＮＯＲＴＨＧＡＴＥ》。","个人·"+rule);
    await blocked(page,sample("C02"),"个人·"+rule);
    pass("个人规则开启","全角英文和中文分别阻断，返回修改保留原稿且未生成回复");
    const first = await inspect(page,"A06","blocked",["个人·"+rule,"第 2 段","自定义"]);
    await page.keyboard.press("Escape");
    await hidden(first.dialog);
    assert.ok(await button(page,"发送消息").isDisabled());
    await button(page,"审核详情").click();
    await first.dialog.waitFor();
    assert.ok((await first.dialog.innerText()).includes("附件 #"+first.number));
    await remove(first.dialog);
    pass("个人规则拦截原件","关闭弹窗仍禁发，重新打开保留同一附件编号和第 2 段定位");
    await toggle(page,false);
    await blocked(page,sample("C01"),"内部项目代号");
    pass("企业规则优先","关闭个人规则后企业关键词仍被拦截");
    const start=Date.now();
    await submit(page,sample("C02"));
    await sent(page,1);
    pass("个人规则关闭","相同中文消息获得本机模型回复，含冷启动 "+(Date.now()-start)+" ms");
    try {
      await enterprise(admin,false);
      await submit(page,sample("C01"));
      await sent(page,2);
      const allowed=await inspect(page,"A01","passed",["附件审核通过"]);
      await remove(allowed.dialog);
    } finally {
      await enterprise(admin,true);
    }
    await blocked(page,sample("C01"),"内部项目代号");
    pass("管理员切换企业规则","关闭后同一会话的代号及纯代号附件通过，重新开启后再次拦截");
    await box(page).fill("");
    const accepted = await inspect(page,"A06","passed",["附件审核通过"]);
    await button(accepted.dialog,"返回对话").click();
    await toggle(page,true);
    await page.getByText(/个人规则已更新，请重新审核/).waitFor();
    assert.ok(await button(page,"发送消息").isDisabled());
    const retried = await inspect(page,"A06","blocked",["个人·"+rule,"第 2 段"],true);
    assert.equal(retried.number,accepted.number);
    await remove(retried.dialog);
    pass("既有附件重新审核","同一文件关闭时通过，重新开启后旧结论失效，原编号复审拦截");

    await box(page).fill("");
    await page.setViewportSize({width:390,height:844});
    const mixed=await inspect(page,"A05","blocked",["电子邮箱","表格 1 第 2 行","内部项目代号","第 2 段"]);
    const bounds=await mixed.dialog.boundingBox();
    assert.ok(bounds.x>=0 && bounds.x+bounds.width<=390 && bounds.y>=0 && bounds.y+bounds.height<=844);
    assert.equal(await button(mixed.dialog,"重新审核").count(),0);
    await remove(mixed.dialog);
    await page.setViewportSize({width:1366,height:900});
    pass("移动端混合命中","390 × 844 下弹窗完整可操作，同时显示脱敏邮箱、企业代号及两处位置");
    for(const [id, terms, label] of [
      ["A03",["电子邮箱","回执 第 2 行"],"隐藏工作表"],
      ["A08",["电子邮箱","幻灯片备注 1","部分内容未能完成审核"],"演讲者备注和覆盖不足提示"],
      ["A09",["电子邮箱","图片"],"图片 OCR"],
    ]) {
      const entry=await inspect(page,id,"blocked",terms);
      await remove(entry.dialog);
      pass(label,"附件 #"+entry.number+" 拦截，显示脱敏片段及位置");
    }
    const bid=await inspect(page,"A04","review",["第 2 页","价格与折扣","商业计划"]);
    await button(bid.dialog,"确认附件风险").click();
    await hidden(bid.dialog);
    await page.getByText(/当前模型不支持发送此格式的原文件/).waitFor();
    assert.ok(await button(page,"发送消息").isDisabled());
    assert.ok((await page.locator(".attachment-preview").innerText()).includes("已确认风险"));
    await button(page,"移除附件").click();
    pass("PDF 复核与发送限制","第 2 页两类商务风险均可见，确认风险后模型不支持原件，发送仍禁用");
    const picker=page.waitForEvent("filechooser");
    await button(page,"上传附件").click();
    await (await picker).setFiles({name:"sample.invalid",mimeType:"text/plain",buffer:Buffer.from("test")});
    await page.getByText(/不支持此文件格式/).waitFor();
    assert.equal(await page.locator(".attachment-preview").count(),0);
    pass("不支持的附件","格式错误有明确提示，不占用附件栏");
    const review = page.locator("#send-review");
    await submit(page,sample("C03"));
    await button(review,"发送脱敏内容").waitFor();
    await button(await rules(page),"取消").click();
    assert.ok(await button(review,"发送脱敏内容").isVisible());
    await toggle(page,false);
    await hidden(review);
    assert.equal(await box(page).inputValue(),sample("C03"));
    pass("已生成预览时修改规则","取消编辑保留预览，保存规则使旧确认失效并保留输入原文");
    await submit(page,sample("C03"));
    await button(review,"发送脱敏内容").waitFor();
    const body=await review.locator("section .review-message").innerText();
    assert.ok(body.includes("[REDACTED_EMAIL_ADDRESS_") && !body.includes("reader@example.test"));
    await photo(page,"masked-review");
    await button(review,"发送脱敏内容").click();
    await sent(page,3);
    await page.reload();
    await sent(page,3);
    const finalMessage=await page.locator(".message.user").last().innerText();
    assert.ok(finalMessage.includes("已脱敏") && finalMessage.includes("[REDACTED_EMAIL_ADDRESS_"));
    assert.ok(!finalMessage.includes("reader@example.test"));
    pass("实际确认发送与历史记录","脱敏预览中邮箱已替换，确认后收到本地回复，刷新后用户消息仍为占位符");
    await link(admin,"进入聊天").click();
    await admin.locator(".session-row.active").waitFor();
    const other=await rules(admin);
    assert.equal(await other.getByLabel("启用规则 "+rule,{exact:true}).count(),0);
    await button(other,"取消").click();
    await link(admin,"进入管理平台").click();
    const removeRule=await rules(page);
    await button(removeRule,"删除规则 "+rule).click();
    await storeRules(removeRule);
    const empty=await rules(page);
    await empty.getByText(/还没有个人规则/).waitFor();
    await button(empty,"取消").click();
    pass("隔离和删除","管理员个人列表无验收员规则，验收员可删除自己的规则并重新打开空列表");

    await link(admin,"审计日志").click();
    const rows=admin.locator("table.prompt-table tbody tr");
    await admin.getByLabel("搜索 Prompt 日志").fill(username);
    await find(admin,"第 1 页 · 共 8 条");
    await rows.nth(7).waitFor();
    const prompts=await rows.allInnerTexts();
    assert.equal(prompts.length,8);
    assert.equal(prompts.filter(s=>s.includes("已拦截")).length,4);
    assert.equal(prompts.filter(s=>s.includes("需审查")).length,2);
    assert.equal(prompts.filter(s=>s.includes("放行")).length,2);
    for(const text of prompts) {
      assert.ok(text.includes(username) && !text.includes("reader@example.test"));
      if (text.includes("已拦截")) {
        assert.ok(text.includes("[REDACTED_BUSINESS]"));
        assert.ok(!text.includes(word) && !text.includes(manifest.keyword) && !text.includes("ＮＯＲＴＨＧＡＴＥ"));
      }
    }
    const sessions = new Set(prompts.map(text=>text.match(/会话 #(\d+)/)[1]));
    assert.equal(sessions.size,1);
    result.session=[...sessions][0];
    result.prompts=prompts;
    await photo(admin,"prompt-audit");
    await admin.getByLabel("按处理结果筛选").selectOption("blocked");
    await hidden(rows.nth(4));
    await rows.nth(3).waitFor();
    assert.equal(await rows.count(),4);
    pass("对话审计与筛选","会话 #"+result.session+" 共 8 条，4 条拦截、2 条需审查、2 条放行，拦截词和邮箱已替换");
    await button(admin,"附件审核日志").click();
    const filter = admin.getByLabel("搜索附件审核日志");
    await filter.fill(username);
    const fileRows=admin.locator("table.attachment-table tbody tr");
    const latest = new Map(result.files.map(row=>[row.number,row]));
    await admin.getByText("第 1 页 · 共 "+latest.size+" 条",{exact:true}).waitFor();
    const files=await fileRows.allInnerTexts();
    assert.equal(files.length,latest.size);
    for(const [number,file] of latest) {
      const row=files.find(text=>text.includes("附件 #"+number+"\n"));
      assert.ok(row && row.includes(username) && !row.includes("@example.test"));
      assert.ok(row.includes(({blocked:"已拦截",review:"需确认",passed:"已通过"})[file.expected]));
      const position={A06:"第 2 段",A05:"表格 1 第 2 行",A08:"幻灯片 1 备注",A03:"工作表第 2 行",A09:"图片",A04:"第 2 页"};
      if(file.expected!=="passed") assert.ok(row.includes(position[file.id]),row);
    }
    result.attachmentAudit=files;
    await photo(admin,"attachment-audit");
    await filter.fill("#"+bid.number);
    await admin.getByText("第 1 页 · 共 1 条",{exact:true}).waitFor();
    assert.ok((await fileRows.first().innerText()).includes("附件 #"+bid.number+"\n"));
    pass("附件日志与编号检索",latest.size+" 份原件均可查，同一编号显示最新复审结果，按编号筛选到第 2 页商务风险");
    await button(admin,"用户管理日志").click();
    await admin.getByLabel("搜索用户管理日志").fill(username);
    const history=admin.locator(".audit-table tbody tr").filter({hasText:username});
    await history.filter({hasText:"用户创建"}).first().waitFor();
    await history.filter({hasText:"登录"}).first().waitFor();
    pass("账号审计","前端可按验收账号查到创建和登录记录");
    await button(page,"退出登录").click();
    await page.waitForURL(base+"/login");
    await page.goto(base+"/app/chat");
    await page.waitForURL(base+"/login");
    pass("退出登录","退出后打开聊天页重新要求登录");

    assert.deepEqual(result.errors,[]);
    result.stepsPassed=true;
  } catch (error) {
    console.error("UAT failed",error.message);
    if (page.url().includes("/app/chat")) await photo(page,"debug").catch(()=>{});
    if (admin.url().includes("/admin") && !(await admin.getByRole("dialog").count()))
      await photo(admin,"debug-admin").catch(()=>{});
    throw error;
  } finally {
    try {
      if (created) {
        await admin.goto(base+"/admin/users");
        await admin.getByLabel("搜索用户",{exact:true}).fill(username);
        const active = admin.getByLabel("启用 "+username,{exact:true});
        await active.waitFor();
        if (await active.isChecked()) await active.click();
        await admin.getByRole("row").filter({has:active}).getByText("已停用",{exact:true}).waitFor();
        await admin.reload();
        await admin.getByLabel("搜索用户",{exact:true}).fill(username);
        await active.waitFor();
        assert.equal(await active.isChecked(),false);
        result.accountDisabled=true;
        pass("测试账号停用","管理员停用验收账号，刷新后仍显示已停用");
        result.complete=result.stepsPassed===true && !result.errors.length;
      }
    } finally {
      result.finished=new Date().toISOString();
      save();
      await browser.close();
    }
  }
}
run().catch(error=>{console.error(error.stack);process.exitCode=1});

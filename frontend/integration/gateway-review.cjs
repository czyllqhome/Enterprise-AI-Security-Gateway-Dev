// Run against the dedicated local QA instance. Only synthetic fixtures are submitted.
const { chromium } = require("playwright");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const root = path.resolve(__dirname, "../..");
const qa = path.join(root, "test_documents/gateway_qa");
const manifest = JSON.parse(fs.readFileSync(path.join(qa,"manifest.json"), "utf8"));
const mode = process.argv[2] || "full";
const url = "http://127.0.0.1:5265";
const result = { chat: [], attachments: [] };
let personalEnabled = false;
const name = "内部项目代号";
const check = "启用规则 " + name;
const file = path.join(qa,"results-" + mode + ".json");
const save = () => fs.writeFileSync(file,JSON.stringify(result,null,2));
const log = row => {console.log(JSON.stringify(row)); save();};
function checkExpectations() {
  assert.equal(result.chat.length, manifest.chat.length + 4);
  assert.equal(result.attachments.length, manifest.attachments.length + 6);
  const expected = new Map([...manifest.chat,...manifest.attachments].map(test=>[test.id,test]));
  for (const row of [...result.chat,...result.attachments]) {
    const test = expected.get(row.id);
    const isFile = row.file !== undefined;
    const types = isFile ? row.pii.map(([name])=>name) : row.types;
    const categories = isFile ? row.business.map(([name])=>name) : row.business;
    const targets = test.expected.split(" + ").filter(t=>t!=="custom" || row.enabled || row.personal);
    const custom = targets.includes("custom");
    const label = row.id+" (enterprise="+row.enabled+", personal="+row.personal+")";
    const emails = targets.some(t=>t.startsWith("email"));
    if (isFile) {
      assert.equal(row.status,"completed",label);
      if (row.id!=="A08") assert.equal(row.incomplete,false,label);
      const locations = [...row.pii,...row.business].map(([,loc])=>loc);
      for (const loc of test.location.split(" + ")) {
        if (row.id==="A05" && !custom && loc==="Paragraph 2") continue;
        if (emails || categories.length) assert.ok(locations.includes(loc==="Image OCR"?"Image":loc),label+" "+loc);
      }
    }
    assert.equal(categories.some(t=>t.startsWith("custom:")),custom,label);
    if (custom) {
      assert.ok(categories.includes(row.personal?"custom:个人·自选项目":"custom:"+name),label);
      assert.equal(row.decision,isFile?"block":"blocked",label);
    }
    if (emails) {
      assert.ok(types.includes("EMAIL_ADDRESS"),label);
      if (test.expected==="email × 2") assert.equal(row.entity_count,2,label);
      if (isFile) assert.equal(row.decision,"block",label);
    }
    if (targets.includes("credential")) assert.ok(types.includes("ACCESS_TOKEN"),label);
    for (const target of targets.filter(t=>!["custom","credential","clean"].includes(t) && !t.startsWith("email"))) {
      assert.ok(categories.includes(target),label+" "+target);
    }
    if (!targets.length || targets.includes("clean")) {
      assert.equal(types.length+categories.length,0,label);
      assert.equal(row.decision,isFile?"allow":"clean",label);
    } else assert.ok(["block","blocked","needs_confirmation"].includes(row.decision),label);
  }
}
async function run() {
  assert.equal(process.env.VITE_API_BASE_URL,"http://127.0.0.1:8065");
  assert.equal(process.env.DEFAULT_ADMIN_USERNAME,"review_qa");
  assert.ok(process.env.DEFAULT_ADMIN_PASSWORD);
  assert.match(mode,/^(full|smoke|verify|files|chat)$/);
  const browser = await chromium.launch({channel:"chrome",headless:true});
  const page = await browser.newPage({viewport:{width:1366,height:930}});
  page.setDefaultTimeout(25000);
  const button = name => page.getByRole("button",{name,exact:true});
  const wait = (part,method="GET") => page.waitForResponse(r =>
    new URL(r.url()).pathname === part && r.request().method() === method,{timeout:160000});
  const read = async res => {
    if (!res.ok()) throw new Error("Gateway returned " + res.status() + " at " + new URL(res.url()).pathname);
    return await res.json();
  };
  page.on("pageerror",error=>console.error(error.message));
  try {
    await page.goto(url+"/login");
    await page.getByPlaceholder("请输入账号").fill(process.env.DEFAULT_ADMIN_USERNAME);
    await page.getByPlaceholder("请输入密码").fill(process.env.DEFAULT_ADMIN_PASSWORD);
    await page.locator("button[type=submit]").click();
    await page.waitForURL(url+"/admin");
    async function configure(on) {
      await page.goto(url+"/admin/scanners");
      await button("新增规则").waitFor();
      const toggle = page.getByLabel(check,{exact:true});
      if (!await toggle.count()) {
        await button("新增规则").click();
        await page.getByPlaceholder("如 内部项目代号").fill(name);
        await page.getByPlaceholder("如 星舟蓝图").fill(manifest.keyword);
      } else {
        assert.equal(await page.getByPlaceholder("如 星舟蓝图").inputValue(),manifest.keyword);
      }
      await toggle.setChecked(on);
      const submit = button("保存商务规则");
      if (await submit.isEnabled()) {
        const req = wait("/api/console/scanners","PUT");
        await submit.click();
        const saved = await read(await req);
        assert.equal(saved.rule_policy.custom_business_rules.find(r=>r.name===name)?.enabled,on);
        await page.getByText("商务敏感规则已保存。").waitFor();
      }
      console.log("custom rule",on);
    }
    async function openChat() {
      const providers = wait("/api/providers");
      const sessions = wait("/api/sessions");
      await page.goto(url+"/app/chat");
      await read(await providers);
      const list = await read(await sessions);
      const picker = page.getByLabel("模型提供商",{exact:true});
      await picker.waitFor();
      if (list.length) await page.locator(".session-list .active").first().waitFor({timeout:2500}).catch(()=>{});
      await picker.selectOption("ollama");
      const session = wait("/api/sessions","POST");
      await button("新建会话").click();
      const data = await read(await session);
      assert.equal(data.provider,"ollama");
      assert.equal(data.model,"qwen3.5:4b");
      await page.locator("textarea:not([readonly])").waitFor();
      return data.id;
    }
    async function personal(on) {
      await button("个人规则").click();
      const dialog = page.getByRole("dialog",{name:"个人规则"});
      const add = dialog.getByRole("button",{name:"新增规则"});
      await add.waitFor();
      const toggle = dialog.getByLabel("启用规则 自选项目");
      if (!await toggle.count()) {
        await add.click();
        await dialog.getByLabel("规则名称",{exact:true}).fill("自选项目");
        await dialog.getByLabel("关键词",{exact:true}).fill(manifest.keyword);
      }
      await toggle.setChecked(on);
      if (await button("保存个人规则").isEnabled()) {
        const req = wait("/api/chat/business-rules","PUT");
        await button("保存个人规则").click();
        const saved = await read(await req);
        assert.equal(saved.rules.find(rule=>rule.name==="自选项目").enabled,on);
      } else await dialog.getByRole("button",{name:"取消"}).click();
      await dialog.waitFor({state:"hidden"});
      personalEnabled = on;
    }
    async function prompt(test,on) {
      const box = page.getByRole("textbox",{name:"输入消息"});
      await box.fill(test.prompt);
      const start=Date.now();
      const response = wait("/api/chat/preview","POST");
      await button("发送消息").click();
      const preview = await read(await response);
      const row = {id:test.id,enabled:on,personal:personalEnabled,session:preview.session_id,event:preview.scan_event_id,
        entity_count:preview.detected_entities.length,
        decision:preview.status,types:preview.entity_types,business:preview.business_sensitive_result.categories.map(c=>c.name),
        scan_ms:preview.scan_duration_ms,elapsed_ms:Date.now()-start};
      result.chat.push(row);
      log(row);
      if (preview.status !== "clean") await button("返回修改").click();
      await page.locator("textarea:not([readonly])").waitFor({timeout:150000});
    }
    async function upload(test,on) {
      const selected = path.join(qa,test.file);
      const start=Date.now();
      const uploadResponse = wait("/api/file-review/files/upload","POST");
      const chooser = page.waitForEvent("filechooser");
      await button("上传附件").click();
      await (await chooser).setFiles(selected);
      const uploaded = await read(await uploadResponse);
      const details = await read(await wait("/api/file-review/files/"+uploaded.id));
      const dialog=page.locator("dialog[open]");
      const review=details.review_result;
      if (review?.review_decision==="allow") await button("审核详情").click();
      await dialog.waitFor();
      const visible=await dialog.innerText();
      const row = {id:test.id,enabled:on,personal:personalEnabled,file:uploaded.id,status:details.status,decision:review?.review_decision,
        pii:review?.pii_result.findings.map(f=>[f.type,f.location]),business:review?.hits.map(f=>[f.category,f.location]),
        scan_ms:review?.duration_ms,elapsed_ms:Date.now()-start,
        title:await dialog.locator("h2").innerText(),incomplete:!!review?.failed_locations.length};
      result.attachments.push(row);
      log(row);
      assert.ok(!/[a-z0-9]@example\.test/i.test(visible));
      assert.equal(details.extracted_text,null);
      assert.ok(!details.extracted_segments.length && !details.storage_path);
      assert.ok(!details.stored_filename && !details.extraction_summary && !details.error_message && !review?.model);
      assert.ok(!review?.hits.some(hit=>hit.matched_text || hit.reason));
      assert.ok(!visible.includes(manifest.keyword));
      if (row.incomplete && row.decision==="block") assert.ok(visible.includes("部分内容未能完成审核"));
      if (on && ["A04","A05","A08"].includes(test.id)) await page.screenshot({path:path.join(qa,test.id+".png")});
      if (review?.review_decision==="block") assert.equal(await dialog.getByText("确认附件风险").count(),0);
      await dialog.getByRole("button",{name:"移除附件",exact:true}).click();
      await dialog.waitFor({state:"hidden"});
    }
    async function audit() {
      for(const session of new Set(result.chat.map(row=>row.session))) {
        const req=wait("/api/logs");
        await page.goto(url+"/admin/logs?session_id="+session);
        let batch=await read(await req);
        const logs=[];
        let rendered=0;
        for (let number=1; ; number++) {
          const items=Array.isArray(batch) ? batch : batch.items;
          assert.ok(items.length && !logs.some(entry=>entry.id===items[0].id),"Expected another Prompt audit page");
          logs.push(...items);
          await page.locator("table.prompt-table tbody tr").first().waitFor();
          if (!Array.isArray(batch)) await page.getByText("第 "+number+" 页 · 共 "+batch.total+" 条",{exact:true}).waitFor();
          rendered+=await page.locator("table.prompt-table tbody tr").count();
          if (Array.isArray(batch) || logs.length>=batch.total) break;
          const next=wait("/api/logs");
          await button("下一页").click();
          batch=await read(await next);
        }
        for (const row of result.chat.filter(row=>row.session===session)) {
          const entry=logs.find(log=>log.scan_event_id===row.event);
          assert.ok(entry);
          assert.equal(entry.decision,({blocked:"blocked",clean:"allowed",needs_confirmation:"review"})[row.decision]);
          if (row.business.some(c=>c.startsWith("custom:"))) assert.ok(!entry.sanitized_content.includes(manifest.keyword));
          row.log=entry.id;
        }
        if(session===result.chat[0].session) await page.screenshot({path:path.join(qa,"prompt-audit.png"),fullPage:true});
        console.log("Prompt audit",session,rendered);
        assert.equal(rendered,logs.length);
      }
      if (result.attachments.length) {
        const req=wait("/api/logs/attachments");
        await page.goto(url+"/admin/logs?tab=attachments");
        let logs=await read(await req);
        const byId=new Map();
        const rendered=[];
        // A later UAT run can push earlier QA uploads off the first page.
        while (logs.items.length) {
          await page.getByText("附件 #"+logs.items[0].id,{exact:true}).waitFor();
          rendered.push(...await page.locator(".attachment-table tbody tr").allInnerTexts());
          for (const entry of logs.items) byId.set(entry.id,entry);
          if (result.attachments.every(row=>byId.has(row.file)) || byId.size>=logs.total) break;
          const next=wait("/api/logs/attachments");
          await button("下一页").click();
          logs=await read(await next);
          assert.ok(!logs.items.length || !byId.has(logs.items[0].id),"Expected another audit page");
        }
        for (const row of result.attachments) {
          const record=byId.get(row.file);
          assert.ok(record);
          assert.equal(record.decision,row.decision);
          for (const [type] of [...row.pii,...row.business]) {
            assert.ok(record.findings.some(finding=>finding.type===type && finding.location),row.id+" "+type);
          }
          assert.ok(rendered.some(text=>text.includes("附件 #"+row.file+"\n")));
          row.audit=record.findings;
        }
        await page.screenshot({path:path.join(qa,"attachments-audit.png"),fullPage:true});
        console.log("Attachment audit",rendered.length);
      }
      result.audit_verified=true;
      save();
      if (mode==="full" || mode==="verify") {
        checkExpectations();
        result.expectations_verified=true;
        save();
      }
    }
    if (mode==="verify") {
      Object.assign(result,JSON.parse(fs.readFileSync(path.join(qa,"results-full.json"),"utf8")));
      result.audit_verified=false;
      result.expectations_verified=false;
      await audit();
      return;
    }
    await configure(true);
    await openChat();
    if(mode!=="files") for (const test of manifest.chat.slice(0,mode==="smoke"?1:undefined)) await prompt(test,true);
    if(mode!=="chat") for (const test of manifest.attachments.slice(0,mode==="smoke"?1:undefined)) await upload(test,true);
    if(mode==="full") {
      await upload(manifest.attachments[8],true);
      try {
        await configure(false);
        await openChat();
        await prompt(manifest.chat[0],false);
        await prompt(manifest.chat[4],false);
        await upload(manifest.attachments[0],false);
        await upload(manifest.attachments[4],false);
        await upload(manifest.attachments[10],false);
        await personal(true);
        await prompt(manifest.chat[0],false);
        await upload(manifest.attachments[0],false);
        await personal(false);
        await prompt(manifest.chat[0],false);
        await upload(manifest.attachments[0],false);
      } finally {
        if (personalEnabled) await personal(false);
        await configure(true);
      }
    }
    await audit();
  } catch(e) {
    console.error("Failure",page.url(), e.message);
    if (!page.url().includes("login")) await page.screenshot({path:path.join(qa,"debug.png")}).catch(()=>{});
    throw e;
  } finally { await browser.close(); }
}
run().catch(e=>{console.error(e.stack); process.exitCode=1;});

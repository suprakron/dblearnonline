"use strict";
const cookie = n => (document.cookie.match("(?:^|; )" + n + "=([^;]*)") || [])[1] || "";

async function post(url, data) {
  const r = await fetch(url, {method: "POST", body: JSON.stringify(data || {}), keepalive: true,
    headers: {"Content-Type": "application/json", "X-CSRFToken": cookie("csrftoken"), "X-Requested-With": "fetch"}});
  const out = await r.json().catch(() => ({error: "ระบบตอบกลับไม่ถูกต้อง ลองโหลดหน้าใหม่"}));
  if (!r.ok && !out.error) out.error = "เชื่อมต่อไม่สำเร็จ ลองอีกครั้ง";
  out.status = r.status;
  return out;
}

{
  const side = document.querySelector(".side"), burger = document.querySelector(".burger");
  if (side && burger) {
    const toggle = () => burger.setAttribute("aria-expanded", side.classList.toggle("open"));
    burger.onclick = toggle;
    document.querySelector(".veil").onclick = toggle;
    addEventListener("keydown", e => { if (e.key === "Escape" && side.classList.contains("open")) { toggle(); burger.focus(); } });
  }
  else if (burger) burger.hidden = true;
  for (const f of document.querySelectorAll("form[data-confirm]"))
    f.addEventListener("submit", e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); });
  for (const f of document.querySelectorAll("form:not(#chat-form)"))
    f.addEventListener("submit", e => {
      if (e.defaultPrevented || (f.method || "").toLowerCase() !== "post") return;
      // กันกดส่งซ้ำ รอให้ค่าของปุ่มถูกส่งไปก่อน
      setTimeout(() => f.querySelectorAll("button:not([type=button])").forEach(b => b.disabled = true));
    });
  addEventListener("pageshow", e => { if (e.persisted) location.reload(); });
  for (const s of document.querySelectorAll("select[data-auto]")) s.onchange = () => s.form.submit();

  if (innerWidth <= 1050) document.querySelector(".lesson aside details")?.removeAttribute("open");

  const unit = +document.body.dataset.unit || 0;
  if (unit && document.body.dataset.beat) {
    const beat = () => { if (!document.hidden) post(document.body.dataset.beat, {unit}).catch(() => {}); };
    beat(); setInterval(beat, 30000);
  }

  /* slides */
  for (const box of document.querySelectorAll(".slides")) {
    const all = [...box.querySelectorAll(".slide")], count = box.querySelector(".count");
    const [prev, next] = box.querySelectorAll(".slides-nav button");
    let at = 0;
    const show = i => {
      at = Math.max(0, Math.min(all.length - 1, i));
      all.forEach((s, k) => s.hidden = k !== at);
      count.textContent = `แผ่น ${at + 1} จาก ${all.length}`;
      prev.disabled = at === 0; next.disabled = at === all.length - 1;
    };
    prev.onclick = () => show(at - 1); next.onclick = () => show(at + 1);
    box.addEventListener("keydown", e => { if (e.key === "ArrowRight") show(at + 1); if (e.key === "ArrowLeft") show(at - 1); });
    show(0);
  }

  /* countdown on the skill page */
  const clock = document.querySelector("[data-left]");
  if (clock) {
    const end = performance.now() + clock.dataset.left * 1000;
    const tick = () => {
      const s = Math.max(0, Math.round((end - performance.now()) / 1000));
      clock.textContent = [s / 3600 | 0, (s / 60 | 0) % 60, s % 60].map(v => String(v).padStart(2, "0")).join(":");
      clock.classList.toggle("low", s < 600);
      if (!s) { clearInterval(timer); setTimeout(() => location.reload(), 1500); }
    };
    const timer = setInterval(tick, 1000); tick();
  }

  /* DB Buddy */
  const fab = document.querySelector(".fab"), chat = document.querySelector(".chat");
  if (fab && chat) {
    const log = chat.querySelector(".log"), form = chat.querySelector("form"), text = form.querySelector("textarea");
    let loaded = false, last = "";
    const add = m => {
      const d = document.createElement("div");
      d.className = "msg" + (m.me ? " me" : ""); d.textContent = m.text;
      for (const r of m.refs || []) {
        const a = document.createElement("a"); a.href = r.url; a.textContent = "อ่านเพิ่ม: " + r.title; d.append(a);
      }
      log.append(d); log.scrollTop = log.scrollHeight; return d;
    };
    const hello = () => add({text: "สวัสดีค่ะ น้องดีบีช่วยอธิบายหลักการ ให้คำใบ้ทีละขั้น และช่วยดูข้อความแจ้งข้อผิดพลาดใน Access ได้ค่ะ วันนี้ติดตรงไหนคะ"});
    const toggle = async open => {
      chat.hidden = !open; fab.setAttribute("aria-expanded", open);
      if (!open) { fab.focus(); return; }
      text.focus();
      if (loaded) return;
      loaded = true;
      try {
        const r = await fetch(chat.dataset.url, {headers: {"X-Requested-With": "fetch"}}), d = await r.json();
        if (d.error) add({text: d.error}); else { if (!d.messages.length) hello(); d.messages.forEach(add); }
      } catch { add({text: "โหลดบทสนทนาไม่ได้ ตรวจอินเทอร์เน็ตแล้วโหลดหน้าใหม่ค่ะ"}); loaded = false; }
    };
    fab.onclick = () => toggle(chat.hidden);
    chat.querySelector("header button").onclick = () => toggle(false);
    chat.addEventListener("keydown", e => { if (e.key === "Escape") toggle(false); });
    text.addEventListener("keydown", e => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
    });
    form.addEventListener("submit", async e => {
      e.preventDefault();
      const value = text.value.trim(), send = form.querySelector("button");
      if (!value || send.disabled) return;
      last = value; text.value = ""; send.disabled = true;
      add({me: true, text: value});
      const wait = add({text: "น้องดีบีกำลังคิด…"});
      try {
        const r = await post(chat.dataset.url, {text: value, unit});
        wait.remove();
        if (r.error) { add({text: r.error}); text.value = value; }
        else {
          if (r.cleaned) add({text: "ระบบตัดข้อมูลส่วนตัวออกจากข้อความก่อนส่งแล้วค่ะ ไม่ต้องพิมพ์ชื่อหรือรหัสมานะคะ"});
          add(r.message);
        }
      } catch {
        wait.remove(); text.value = value;
        add({text: "เชื่อมต่อไม่ได้ค่ะ ตรวจอินเทอร์เน็ต โหลดหน้าใหม่ หรือทบทวนบทเรียนก่อนนะคะ ถ้ายังใช้ไม่ได้ให้แจ้งครู"});
      }
      send.disabled = false; text.focus();
    });
    chat.querySelector(".to-teacher").addEventListener("click", () => {
      try { if (last) sessionStorage.setItem("ask", last); } catch {}
    });
  }
  const ask = document.querySelector("#contact-form #id_message");
  if (ask) try { if (!ask.value) ask.value = sessionStorage.getItem("ask") || ""; sessionStorage.removeItem("ask"); } catch {}
}

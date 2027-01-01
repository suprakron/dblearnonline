"use strict";
{
  const data = JSON.parse(document.querySelector("#exam-data").textContent), root = document.querySelector("#exam");
  const qs = data.questions, el = id => document.querySelector(id);
  const end = performance.now() + data.left * 1000, pending = {};
  let at = Math.min(data.current, qs.length - 1), busy = null, done = false;

  const say = (t, bad) => { el("#save").textContent = t; el("#save").classList.toggle("timer", !!bad); };

  async function flush() {
    if (busy) return busy;
    const batch = {...pending};
    busy = (async () => {
      try {
        const r = await post(root.dataset.save, {answers: batch, current: at});
        if (r.closed) { leave(); return false; }
        if (r.error) { say(r.error, true); return false; }
        for (const q in batch) if (pending[q] === batch[q]) delete pending[q];
        say(Object.keys(pending).length ? "กำลังบันทึก…" : "บันทึกคำตอบแล้ว");
        return true;
      } catch { say("อินเทอร์เน็ตหลุด ระบบจะบันทึกให้เมื่อเชื่อมต่อได้", true); return false; }
      finally { busy = null; }
    })();
    return busy;
  }
  setInterval(() => { if (Object.keys(pending).length && !done) flush(); }, 3000);

  function nav() {
    const box = el(".qnav"); box.replaceChildren();
    qs.forEach((q, i) => {
      const b = document.createElement("button");
      b.type = "button"; b.textContent = i + 1;
      b.className = (q.answer ? "has " : "") + (i === at ? "cur" : "");
      b.setAttribute("aria-label", `ข้อ ${i + 1} ${q.answer ? "ตอบแล้ว" : "ยังไม่ตอบ"}`);
      if (i === at) b.setAttribute("aria-current", "true");
      b.onclick = () => go(i); box.append(b);
    });
    el("#count").textContent = `ตอบแล้ว ${qs.filter(q => q.answer).length} จาก ${qs.length} ข้อ`;
  }

  function show() {
    const q = qs[at];
    el("#qno").textContent = `ข้อ ${at + 1} จาก ${qs.length}`;
    el(".qtext").textContent = q.text;
    el("#qimg").hidden = !q.image; if (q.image) el("#qimg").src = q.image; else el("#qimg").removeAttribute("src");
    const box = el("#choices"); box.replaceChildren();
    q.choices.forEach(([id, text], i) => {
      const l = document.createElement("label"), r = document.createElement("input"), s = document.createElement("span");
      l.className = "opt"; r.type = "radio"; r.name = "choice"; r.checked = q.answer === id;
      s.textContent = `${"กขคง"[i]}. ${text}`;
      r.onchange = () => { q.answer = id; pending[q.id] = id; say("กำลังบันทึก…"); nav(); flush(); };
      l.append(r, s); box.append(l);
    });
    el("#prev").disabled = at === 0; el("#nextq").disabled = at === qs.length - 1;
    nav();
  }
  const go = i => { at = Math.max(0, Math.min(qs.length - 1, i)); show(); if (!busy) flush(); };
  el("#prev").onclick = () => go(at - 1); el("#nextq").onclick = () => go(at + 1);

  const leave = () => { done = true; removeEventListener("beforeunload", warn); location.replace(root.dataset.home); };
  const warn = e => { if (Object.keys(pending).length && !done) e.preventDefault(); };
  addEventListener("beforeunload", warn);

  const form = el("#submit-form");
  form.addEventListener("submit", async e => {
    e.preventDefault();
    const left = qs.filter(q => !q.answer).length;
    if (!confirm((left ? `ยังไม่ได้ตอบ ${left} ข้อ ` : "ตอบครบทุกข้อแล้ว ") + "ส่งแล้วกลับมาแก้ไม่ได้ ยืนยันส่งข้อสอบ?")) return;
    if (busy) await busy;
    while (Object.keys(pending).length) if (!await flush()) return;
    done = true; form.submit();
  });

  const tick = () => {
    const s = Math.max(0, Math.ceil((end - performance.now()) / 1000));
    el("#time").textContent = `${String(s / 60 | 0).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
    el("#time").classList.toggle("low", s <= 300);
    if (!s && !done) { done = true; clearInterval(timer); setTimeout(leave, 1200); }
  };
  const timer = setInterval(tick, 500);
  tick(); show();
}

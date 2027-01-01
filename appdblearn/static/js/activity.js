"use strict";
{
  const box = document.querySelector("#activity"), kind = box.dataset.kind;
  const button = box.querySelector(".check"), out = box.querySelector(".feedback"), next = document.querySelector("#next");
  const saved = JSON.parse(document.querySelector("#saved").textContent) || {};
  let answer = {...saved};

  const html = (parent, markup) => { const d = document.createElement("div"); d.innerHTML = markup; parent.append(d); };
  const unlock = () => { if (next) { next.disabled = false; next.title = ""; } };
  const clearBad = () => box.querySelectorAll(".bad").forEach(e => e.classList.remove("bad"));

  async function check() {
    button.disabled = true;
    let r;
    try { r = await post(box.dataset.url, {answer}); } catch { r = {error: "ส่งคำตอบไม่ได้ ตรวจอินเทอร์เน็ตแล้วลองอีกครั้ง"}; }
    button.disabled = false;
    out.replaceChildren(); out.hidden = false; out.className = "feedback note" + (r.ok ? " ok" : "");
    const title = document.createElement("h3");
    title.textContent = r.error || (r.ok ? "ถูกต้อง เก่งมาก" : "ยังไม่ถูกทั้งหมด ลองคิดอีกครั้ง");
    out.append(title);
    clearBad();
    if (r.ok) { html(out, r.explanation); unlock(); }
    else if (!r.error) {
      for (const i of r.wrong) box.querySelector(`[data-item="${i}"]`)?.classList.add("bad");
      html(out, "<b>คำใบ้</b>" + r.hint);
      if (r.explanation) html(out, "<b>อธิบายเหตุผล</b>" + r.explanation);
      if (r.review) {
        const a = document.createElement("a");
        a.href = r.review.url; a.className = "btn small"; a.textContent = "ย้อนทบทวน: " + r.review.title; out.append(a);
      }
    }
    out.scrollIntoView({block: "nearest"});
  }
  if (button) button.onclick = check;

  if (kind === "choice") {
    for (const i of box.querySelectorAll("input")) {
      i.checked = answer.choice === i.value; i.onchange = () => { answer = {choice: i.value}; };
    }
  } else if (kind === "match") {
    for (const s of box.querySelectorAll("select")) {
      s.value = answer[s.name] ?? ""; s.onchange = () => { answer[s.name] = s.value; };
    }
  } else if (kind === "practice") {
    const ticks = [...box.querySelectorAll("input")];
    for (const t of ticks) {
      t.checked = !!answer[t.name];
      t.onchange = async () => {
        answer[t.name] = t.checked;
        try { const r = await post(box.dataset.url, {answer}); if (r.ok) unlock(); if (r.error) throw 0; }
        catch { t.checked = !t.checked; answer[t.name] = t.checked; alert("บันทึกไม่ได้ ตรวจอินเทอร์เน็ตแล้วลองอีกครั้ง"); }
      };
    }
  } else if (kind === "drag") {
    /* ลากด้วยเมาส์ หรือแตะรายการแล้วแตะกลุ่ม (มือถือและคีย์บอร์ด) */
    const bank = box.querySelector(".bank"), buckets = [...box.querySelectorAll(".bucket")];
    let picked = null;
    const pick = t => {
      picked?.setAttribute("aria-pressed", "false");
      picked = picked === t ? null : t; picked?.setAttribute("aria-pressed", "true");
    };
    const place = (tile, zone) => {
      zone.append(tile); tile.classList.remove("bad");
      if (zone === bank) delete answer[tile.dataset.item]; else answer[tile.dataset.item] = zone.dataset.target;
      if (picked) pick(picked);
    };
    for (const t of box.querySelectorAll(".tile")) {
      t.onclick = e => { e.stopPropagation(); pick(t); };
      t.addEventListener("dragstart", e => { e.dataTransfer.setData("text/plain", t.dataset.item); if (picked !== t) pick(t); });
      const at = answer[t.dataset.item], zone = buckets.find(b => b.dataset.target === String(at));
      if (zone) zone.append(t);
    }
    for (const z of [bank, ...buckets]) {
      z.onclick = () => { if (picked) place(picked, z); };
      z.onkeydown = e => { if (e.target === z && (e.key === "Enter" || e.key === " ") && picked) { e.preventDefault(); place(picked, z); } };
      z.ondragover = e => { e.preventDefault(); z.classList.add("over"); };
      z.ondragleave = () => z.classList.remove("over");
      z.ondrop = e => { e.preventDefault(); z.classList.remove("over"); if (picked) place(picked, z); };
    }
  }
}

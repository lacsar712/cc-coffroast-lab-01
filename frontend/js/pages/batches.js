/* 咖啡烘焙曲线台 · 烘焙批 */
(function () {
  const api = "/api/batches";
  const title = "烘焙批";

  async function refresh() {
    const rows = await CF.get(api);
    CF.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "note"]);
    const sum = await CF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  // 开批票夹：只读已入档（正式）生豆集合，草稿影子不进下拉、不进卡片
  async function refreshEligible() {
    const data = await CF.get(api + "/eligible-beans");
    const items = data.items || [];
    const sel = document.getElementById("bean-lot-select");
    sel.innerHTML = "";
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = items.length ? "请选择已入档生豆号" : "暂无已入档生豆，不可开批";
    sel.appendChild(placeholder);
    items.forEach((b) => {
      const opt = document.createElement("option");
      opt.value = b.bean_lot;
      opt.textContent = b.bean_lot + "（" + b.status + " · " + b.origin + " · " + b.kg + "kg）";
      sel.appendChild(opt);
    });
    const box = document.getElementById("eligible-box");
    if (!items.length) {
      box.innerHTML = '<span class="chip warn">无已入档生豆</span> <span class="muted">草稿生豆须先在生豆入仓页转为正式，方可开烘焙批</span>';
      return;
    }
    box.innerHTML = "<table><thead><tr><th>bean_lot</th><th>status</th><th>origin</th><th>kg</th></tr></thead><tbody>" +
      items.map((b) => "<tr><td>" + b.bean_lot + "</td><td><span class='chip ok'>" + b.status + "</span></td><td>" + b.origin + "</td><td>" + b.kg + "</td></tr>").join("") +
      "</tbody></table>";
  }

  function bind() {
    CF.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => CF.flash(e, true));
    document.getElementById("btn-eligible").onclick = () => refreshEligible().catch((e) => CF.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await CF.post(api, body);
        CF.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
        await refreshEligible();
      } catch (ex) {
        // 拒因（草稿/未入档/双写）由后端钉回，flash 原样弹出，烘焙计数不增
        CF.flash(ex, true);
      }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await CF.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        CF.renderReadiness(document.getElementById("readiness-box"), out.readiness);
        // 钉开批门闩灯：草稿生豆显式阻断红，不得假绿
        const bo = out.readiness && out.readiness.batch_open;
        if (bo) {
          const chip = document.createElement("div");
          chip.style.marginTop = "8px";
          chip.innerHTML = bo.ok
            ? '<span class="chip ok">可开批</span> <span class="muted">' + bo.bean_lot + " · " + bo.bean_status + "</span>"
            : '<span class="chip warn">禁开批</span> <span class="muted">' + (bo.reason || ("生豆号 " + bo.bean_lot + " 未入档")) + "</span>";
          document.getElementById("readiness-box").appendChild(chip);
        }
      } catch (ex) { CF.flash(ex, true); };
    };
  }
  function start() {
    bind();
    setTimeout(async () => {
      try { await CF.boot(title); await refresh(); await refreshEligible(); }
      catch (e) { CF.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();

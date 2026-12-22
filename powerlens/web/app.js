/* PowerLens 前端面板：零依赖，Canvas 自绘曲线 + SSE 实时推送 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const MAX_POINTS = 180;

  const C = {
    cpu: "#63f0be",
    mem: "#6cb8ff",
    gpu: "#b690ff",
    down: "#6cb8ff",
    up: "#ff8fc7",
    grid: "rgba(255,255,255,0.055)",
    axis: "#5d6e83",
  };

  const BREAKDOWN = [
    { key: "cpu", label: "CPU", color: "#63f0be" },
    { key: "gpu", label: "GPU", color: "#b690ff" },
    { key: "dram", label: "内存", color: "#6cb8ff" },
    { key: "storage", label: "存储", color: "#ffc46b" },
    { key: "network", label: "网络", color: "#ff8fc7" },
    { key: "display", label: "屏幕", color: "#8de0ff" },
    { key: "base", label: "主板等", color: "#55657a" },
  ];

  const MODE_TEXT = {
    measured: "实测",
    hybrid: "半实测",
    estimated: "模型估算",
    unavailable: "不可用",
  };

  const num = (v, d = 1) => (v === null || v === undefined || Number.isNaN(Number(v)) ? "—" : Number(v).toFixed(d));

  function duration(seconds) {
    if (seconds === null || seconds === undefined) return "—";
    const s = Math.max(0, Math.round(seconds));
    const d = Math.floor(s / 86400);
    const h = Math.floor((s % 86400) / 3600);
    const m = Math.floor((s % 3600) / 60);
    if (d > 0) return `${d}天${h}小时`;
    if (h > 0) return `${h}小时${m}分`;
    if (m > 0) return `${m}分`;
    return `${s}秒`;
  }

  function minutesLabel(min) {
    if (min === null || min === undefined) return "—";
    const m = Math.round(min);
    return m >= 60 ? `${Math.floor(m / 60)}小时${m % 60}分` : `${m}分钟`;
  }

  /* ---------------------------------------------------------- 曲线图 */
  class Trend {
    constructor(canvas, series, opts) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.series = series;
      this.opts = opts || {};
      this.data = {};
      series.forEach((s) => (this.data[s.key] = []));
      this.resize();
      window.addEventListener("resize", () => this.resize());
    }

    resize() {
      const dpr = window.devicePixelRatio || 1;
      const rect = this.canvas.getBoundingClientRect();
      this.w = Math.max(120, rect.width);
      this.h = Math.max(80, rect.height || 150);
      this.canvas.width = Math.round(this.w * dpr);
      this.canvas.height = Math.round(this.h * dpr);
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.draw();
    }

    push(values) {
      this.series.forEach((s) => {
        const arr = this.data[s.key];
        const v = values[s.key];
        arr.push(v === null || v === undefined || Number.isNaN(Number(v)) ? null : Number(v));
        while (arr.length > MAX_POINTS) arr.shift();
      });
      this.draw();
    }

    draw() {
      const ctx = this.ctx;
      const w = this.w;
      const h = this.h;
      const padL = 34;
      const padR = 8;
      const padT = 8;
      const padB = 18;
      ctx.clearRect(0, 0, w, h);

      let peak = 0;
      this.series.forEach((s) => this.data[s.key].forEach((v) => { if (v !== null && v > peak) peak = v; }));
      let max = this.opts.fixedMax || peak * 1.25;
      max = Math.max(max, this.opts.minMax || 10);
      if (!isFinite(max) || max <= 0) max = 10;

      const plotW = w - padL - padR;
      const plotH = h - padT - padB;
      const y = (v) => padT + plotH - (Math.min(v, max) / max) * plotH;

      ctx.font = "9.5px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif";
      ctx.fillStyle = C.axis;
      ctx.strokeStyle = C.grid;
      ctx.lineWidth = 1;

      for (let i = 0; i <= 3; i++) {
        const v = (max / 3) * i;
        const yy = Math.round(y(v)) + 0.5;
        ctx.beginPath();
        ctx.moveTo(padL, yy);
        ctx.lineTo(w - padR, yy);
        ctx.stroke();
        ctx.textAlign = "right";
        ctx.textBaseline = "middle";
        ctx.fillText(v >= 100 ? v.toFixed(0) : v.toFixed(v < 10 ? 1 : 0), padL - 6, yy);
      }

      ctx.textAlign = "left";
      ctx.textBaseline = "alphabetic";
      ctx.fillText(`-${MAX_POINTS}s`, padL, h - 5);
      ctx.textAlign = "right";
      ctx.fillText("现在", w - padR, h - 5);

      const step = plotW / (MAX_POINTS - 1);
      let drew = false;

      this.series.forEach((s) => {
        const arr = this.data[s.key];
        if (!arr.length) return;
        const pts = [];
        for (let i = 0; i < arr.length; i++) {
          const v = arr[i];
          const idxFromRight = arr.length - 1 - i;
          const x = w - padR - idxFromRight * step;
          if (v === null) { pts.push(null); continue; }
          pts.push([x, y(v)]);
        }
        const valid = pts.filter(Boolean);
        if (!valid.length) return;
        drew = true;

        if (s.area) {
          const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
          grad.addColorStop(0, hexA(s.color, 0.28));
          grad.addColorStop(1, hexA(s.color, 0));
          ctx.beginPath();
          ctx.moveTo(valid[0][0], padT + plotH);
          valid.forEach((p) => ctx.lineTo(p[0], p[1]));
          ctx.lineTo(valid[valid.length - 1][0], padT + plotH);
          ctx.closePath();
          ctx.fillStyle = grad;
          ctx.fill();
        }

        ctx.beginPath();
        let started = false;
        pts.forEach((p) => {
          if (!p) { started = false; return; }
          if (!started) { ctx.moveTo(p[0], p[1]); started = true; }
          else ctx.lineTo(p[0], p[1]);
        });
        ctx.strokeStyle = s.color;
        ctx.lineWidth = s.width || 1.8;
        ctx.lineJoin = "round";
        ctx.lineCap = "round";
        if (s.glow !== false) {
          ctx.shadowColor = hexA(s.color, 0.55);
          ctx.shadowBlur = 7;
        }
        ctx.stroke();
        ctx.shadowBlur = 0;

        const last = valid[valid.length - 1];
        ctx.beginPath();
        ctx.arc(last[0], last[1], 2.4, 0, Math.PI * 2);
        ctx.fillStyle = s.color;
        ctx.fill();
      });

      if (!drew) {
        ctx.fillStyle = "#55657a";
        ctx.textAlign = "center";
        ctx.fillText("等待采样数据…", padL + plotW / 2, padT + plotH / 2);
      }
    }
  }

  function hexA(hex, alpha) {
    const h = hex.replace("#", "");
    const r = parseInt(h.substring(0, 2), 16);
    const g = parseInt(h.substring(2, 4), 16);
    const b = parseInt(h.substring(4, 6), 16);
    return `rgba(${r},${g},${b},${alpha})`;
  }

  const chartPower = new Trend($("chartPower"), [{ key: "power", color: C.cpu, area: true }], { minMax: 20 });
  const chartLoad = new Trend(
    $("chartLoad"),
    [
      { key: "cpu", color: C.cpu },
      { key: "gpu", color: C.gpu },
      { key: "mem", color: C.mem, width: 1.2, glow: false },
    ],
    { fixedMax: 100 }
  );
  const chartNet = new Trend(
    $("chartNet"),
    [
      { key: "down", color: C.down, area: true },
      { key: "up", color: C.up, width: 1.4, glow: false },
    ],
    { minMax: 1 }
  );

  const chartCluster = new Trend($("chartCluster"), [{ key: "power", color: C.cpu, area: true }], { minMax: 50 });
  let clusterSeeded = false;

  function esc(v) {
    return String(v === null || v === undefined ? "" : v)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  /* ---------------------------------------------------------- 局域网聚合 */
  const MODE_SHORT = { measured: "实测", hybrid: "半实测", estimated: "估算" };

  function renderCluster(data) {
    const enabled = data.enabled !== false;
    const isNative = !!data.native;
    const s = data.summary || {};
    const devices = data.devices || [];
    const online = Number(s.devices_online || 0);

    if (isNative) {
      $("lanPill").textContent = "Android 本机";
    } else {
      $("lanPill").textContent = enabled ? `局域网 ${online} 台` : "局域网已关闭";
    }
    let status = enabled
      ? `${online} / ${devices.length} 台在线 · 每 2 秒自动刷新`
      : "局域网功能已关闭（--no-lan）";
    if (isNative) status = "Android 本机模式 · 每 1 秒本机采集 · 离线可用";
    if (enabled && !isNative && data.udp_error) status += ` · ${data.udp_error}`;
    $("lanStatus").textContent = status;
    $("lanControls").style.display = enabled && !isNative ? "" : "none";

    $("lanTotalW").textContent = num(s.power_total_w, 1);
    const pm = s.power_by_mode || {};
    const estN = Number(s.power_estimated_devices || 0);
    $("lanModes").textContent =
      `实测 ${num(pm.measured, 1)} · 半实测 ${num(pm.hybrid, 1)} · 估算 ${num(pm.estimated, 1)} W` +
      (estN ? `（${estN} 台为估算）` : "");

    $("lanOnline").textContent = `${online} 台`;
    const plat = s.platforms || {};
    const platKeys = Object.keys(plat);
    $("lanPlatforms").textContent = platKeys.length ? platKeys.map((k) => `${k} × ${plat[k]}`).join(" · ") : "—";

    $("lanAvgCpu").textContent = s.avg_cpu_percent === null || s.avg_cpu_percent === undefined ? "—" : `${num(s.avg_cpu_percent, 1)}%`;
    $("lanPeakCpu").textContent = s.max_cpu_percent === null || s.max_cpu_percent === undefined ? "单机峰值 —" : `单机峰值 ${num(s.max_cpu_percent, 1)}%`;

    $("lanMem").textContent = s.mem_total_gb ? `${num(s.mem_used_gb, 1)} / ${num(s.mem_total_gb, 0)} GB` : "—";
    $("lanMemSub").textContent = s.mem_percent === null || s.mem_percent === undefined ? "总占用 —" : `总占用 ${num(s.mem_percent, 0)}%`;

    $("lanNet").textContent = `↓ ${num(s.net_down_mbps, 2)}  ↑ ${num(s.net_up_mbps, 2)}`;
    $("lanTodayWh").textContent = `${num(s.today_wh, 2)} Wh`;
    $("lanCost").textContent = `≈ ¥ ${num(s.today_cost, 3)} · 各机按本地电价`;

    const tbody = $("lanRows");
    tbody.innerHTML = "";
    if (!devices.length) {
      tbody.innerHTML = '<tr><td colspan="9"><div class="lan-empty">暂无设备。等待局域网信标，或在下方手动添加设备 / 扫描网段。</div></td></tr>';
    }
    devices.forEach((d) => {
      const tr = document.createElement("tr");
      if (d.is_self) tr.className = "self";
      const dotCls = d.is_self ? "dot self" : d.online ? "dot on" : "dot";
      const tags = (d.is_self ? '<span class="tag">本机</span>' : "") +
        (d.manual && !d.is_self ? '<span class="tag manual">手动</span>' : "");
      const hasPower = d.power_w !== null && d.power_w !== undefined && Number.isFinite(Number(d.power_w));
      let powerCell;
      if (!d.online) powerCell = '<span style="color:#63748a">离线</span>';
      else if (!hasPower) powerCell = "—";
      else {
        const mode = d.power_mode || "";
        powerCell = `${num(d.power_w, 1)} W` +
          (mode ? ` <span class="tag m-${esc(mode)}">${MODE_SHORT[mode] || esc(mode)}</span>` : "");
      }
      const cpuCell = d.online && d.cpu_percent !== null && d.cpu_percent !== undefined ? `${num(d.cpu_percent, 0)}%` : "—";
      const memCell = d.online && d.mem_percent !== null && d.mem_percent !== undefined
        ? `${num(d.mem_percent, 0)}% · ${num(d.mem_used_gb, 1)} GB` : "—";
      const tempCell = d.online && d.temp_c !== null && d.temp_c !== undefined ? `${num(d.temp_c, 0)} °C` : "—";
      const todayCell = d.online && d.today_wh !== null && d.today_wh !== undefined ? `${num(d.today_wh, 2)} Wh` : "—";
      const removeBtn = d.manual && !d.is_self
        ? `<button class="btn ghost" data-remove="${esc(d.key)}" title="移除这台设备">移除</button>` : "";
      const errAttr = d.error ? ` title="${esc(d.error)}"` : "";
      tr.innerHTML =
        `<td><i class="${dotCls}"></i><span${errAttr}>${esc(d.name)}</span>${tags}</td>` +
        `<td>${esc(d.ip)}:${esc(d.port)}</td>` +
        `<td>${esc(d.platform_label || "—")}</td>` +
        `<td>${powerCell}</td>` +
        `<td>${cpuCell}</td>` +
        `<td>${memCell}</td>` +
        `<td>${tempCell}</td>` +
        `<td>${todayCell}</td>` +
        `<td>${removeBtn}</td>`;
      tbody.appendChild(tr);
    });

    const history = Array.isArray(data.history) ? data.history : [];
    if (!clusterSeeded && history.length) {
      chartCluster.data.power = history.map((p) => p.power);
      chartCluster.draw();
      clusterSeeded = true;
    } else if (clusterSeeded) {
      chartCluster.push({ power: Number(s.power_total_w || 0) });
    }
  }

  function setLanMsg(text) {
    $("lanMsg").textContent = text || "";
  }

  async function pollCluster() {
    try {
      const res = await fetch("/api/cluster", { cache: "no-store" });
      renderCluster(await res.json());
    } catch (err) {
      $("lanPill").textContent = "局域网 —";
    }
  }

  $("peerAdd").addEventListener("click", async () => {
    const raw = $("peerInput").value.trim();
    if (!raw) return;
    setLanMsg("正在添加…");
    try {
      const res = await fetch("/api/peers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ address: raw }),
      });
      const data = await res.json();
      if (data.ok) {
        $("peerInput").value = "";
        setLanMsg(`已添加 ${data.peer.ip}:${data.peer.port}，等待首次采样…`);
        pollCluster();
      } else {
        setLanMsg(data.error || "添加失败");
      }
    } catch (err) {
      setLanMsg("请求失败，请检查服务是否在运行");
    }
  });

  $("scanBtn").addEventListener("click", async () => {
    const cidr = $("scanInput").value.trim();
    if (!cidr) {
      setLanMsg("请输入网段，例如 192.168.1.0/24");
      return;
    }
    const btn = $("scanBtn");
    btn.disabled = true;
    setLanMsg(`正在扫描 ${cidr}，/24 网段约需 1~3 秒…`);
    try {
      const res = await fetch("/api/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cidr }),
      });
      const data = await res.json();
      if (data.ok) {
        setLanMsg(`扫描 ${data.scanned} 个地址，发现 ${data.found.length} 台设备` +
          (data.found.length ? `：${data.found.join("、")}` : "") +
          (data.self_skipped ? "（已跳过本机）" : ""));
        pollCluster();
      } else {
        setLanMsg(data.error || "扫描失败");
      }
    } catch (err) {
      setLanMsg("扫描请求失败");
    } finally {
      btn.disabled = false;
    }
  });

  $("lanRows").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-remove]");
    if (!btn) return;
    const key = btn.getAttribute("data-remove");
    btn.disabled = true;
    try {
      const res = await fetch("/api/peers", {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key }),
      });
      const data = await res.json();
      setLanMsg(data.ok ? "已移除该设备" : "移除失败（设备可能已被移除）");
      pollCluster();
    } catch (err) {
      setLanMsg("移除请求失败");
    }
  });

  /* ---------------------------------------------------------- 渲染 */
  function renderPower(power) {
    const total = Number(power.total_w || 0);
    $("powerTotal").textContent = total.toFixed(1);
    const mode = power.mode || "unavailable";
    const badge = $("powerMode");
    badge.textContent = MODE_TEXT[mode] || mode;
    badge.className = "badge" + (mode === "measured" ? "" : mode === "hybrid" ? " hybrid" : " estimated");
    $("powerNote").textContent = power.note || "";

    const bd = power.breakdown || {};
    const stack = $("powerStack");
    const legend = $("powerLegend");
    stack.innerHTML = "";
    legend.innerHTML = "";
    BREAKDOWN.forEach((item) => {
      const v = Number(bd[item.key] || 0);
      if (v <= 0) return;
      const seg = document.createElement("div");
      seg.className = "seg";
      seg.style.background = item.color;
      seg.style.width = total > 0 ? `${(v / total) * 100}%` : "0%";
      seg.title = `${item.label} ${num(v, 2)} W`;
      stack.appendChild(seg);

      const li = document.createElement("li");
      li.innerHTML = `<i style="background:${item.color}"></i>${item.label}<b>${num(v, 1)} W</b>`;
      legend.appendChild(li);
    });
    if (!legend.children.length) {
      legend.innerHTML = '<li style="grid-column:span 2">暂无可分解的功耗数据</li>';
    }

    const conf = Math.round((power.confidence || 0) * 100);
    $("powerChartSub").textContent = `W · 近 3 分钟 · 置信度 ${conf}%`;
    chartPower.push({ power: total });
  }

  function renderCpu(cpu, procs) {
    const pct = Number(cpu.percent || 0);
    $("cpuPct").textContent = pct.toFixed(0);
    $("cpuRing").style.setProperty("--p", Math.min(100, pct).toFixed(1));
    $("cpuModel").textContent = cpu.model || "—";
    $("cpuFreq").textContent = cpu.freq_mhz ? `${(cpu.freq_mhz / 1000).toFixed(2)} GHz` : "—";
    $("cpuCores").textContent = `${cpu.cores || "—"} / ${cpu.threads || "—"}`;
    $("cpuTemp").textContent = cpu.temp_c ? `${cpu.temp_c} °C` : "—";
    $("cpuLoad").textContent = cpu.load ? cpu.load.map((v) => v.toFixed(2)).join(" / ") : "—";

    const bars = $("coreBars");
    const cores = cpu.per_core || [];
    if (bars.children.length !== cores.length) {
      bars.innerHTML = "";
      cores.forEach(() => bars.appendChild(document.createElement("i")));
    }
    cores.forEach((v, i) => {
      const el = bars.children[i];
      if (el) {
        el.style.setProperty("--h", `${Math.min(100, Math.max(2, v))}%`);
        el.title = `核心 ${i} · ${v}%`;
      }
    });
    if (cores.length) {
      const max = Math.max(...cores);
      $("coreHint").textContent = `${cores.length} 核 · 峰值 ${max}%`;
    }
  }

  function renderMemory(mem, procs) {
    const pct = Number(mem.percent || 0);
    $("memPct").textContent = pct.toFixed(0);
    $("memRing").style.setProperty("--p", Math.min(100, pct).toFixed(1));
    $("memUsed").textContent = `${num(mem.used_gb, 1)} GB`;
    $("memAvail").textContent = `${num(mem.available_gb, 1)} GB`;
    $("memSwap").textContent = mem.swap_total_gb ? `${num(mem.swap_percent, 0)}%` : "未启用";
    $("memSub").textContent = `${num(mem.used_gb, 1)} / ${num(mem.total_gb, 0)} GB`;
    $("memTotalLabel").textContent = `${num(mem.total_gb, 1)} GB`;
    $("memBar").style.width = `${Math.min(100, pct)}%`;
    if (procs) $("procCount").textContent = `${procs.count || 0} 个`;
  }

  function renderBattery(power) {
    const b = power.battery;
    const host = $("battBody");
    const hasBattery = power.battery_present && b && b.percent !== null && b.percent !== undefined;

    let row = $("battRow");
    if (hasBattery) {
      if (!row) {
        row = document.createElement("div");
        row.id = "battRow";
        row.innerHTML =
          '<div class="mini-label"><span id="battLabel">电池</span><span id="battPct">—</span></div>' +
          '<div class="batt-bar"><span id="battFill"></span></div>';
        host.insertBefore(row, host.firstChild);
      }
      const stateMap = { Charging: "充电中", Discharging: "放电中", Full: "已充满", "Not charging": "未充电" };
      $("battLabel").textContent = stateMap[b.state] || b.state || "电池";
      $("battPct").textContent = `${num(b.percent, 0)}%`;
      $("battFill").style.width = `${Math.min(100, b.percent)}%`;
      $("battState").textContent = `${num(b.percent, 0)}% · ${stateMap[b.state] || b.state || ""}`;
      if (b.watts) $("battState").textContent += ` · ${num(b.watts, 1)}W`;
    } else {
      if (row) row.remove();
      $("battState").textContent = "无电池 / 桌面供电";
    }

    $("sessionWh").textContent = `${num(power.session_wh, 2)} Wh`;
    $("todayWh").textContent = `${num(power.today_wh, 2)} Wh`;
    $("todayCost").textContent = `¥ ${num(power.today_cost, 3)}`;
    $("runtime").textContent = power.runtime_min ? minutesLabel(power.runtime_min) : "—";
    $("lifeWh").textContent = `${num(power.lifetime_wh, 2)} Wh`;
  }

  function renderGpu(gpu) {
    const host = $("gpu");
    $("gpuSource").textContent = gpu.source || "";
    if (!gpu.available || !(gpu.gpus || []).length) {
      const hint = gpu.hint === false ? "" : "<br />可安装 nvidia-smi 或使用独显机型获得 GPU 功耗。";
      host.innerHTML = `<p class="empty">${gpu.note || "未检测到可读取的 GPU 接口"}${hint}</p>`;
      return;
    }
    host.innerHTML = "";
    gpu.gpus.slice(0, 2).forEach((g) => {
      const util = g.util_percent;
      const div = document.createElement("div");
      div.className = "row";
      div.style.flexDirection = "column";
      div.style.alignItems = "stretch";
      div.style.gap = "7px";
      div.innerHTML =
        `<div style="display:flex;justify-content:space-between;gap:8px">
           <span class="name" title="${g.name}">${g.name}</span>
           <span class="val">${util !== null && util !== undefined ? util + "%" : "—"}</span>
         </div>
         <div class="bar"><span style="width:${util || 0}%;background:linear-gradient(90deg,#b690ff,#6cb8ff)"></span></div>
         <div style="display:flex;justify-content:space-between;font-size:11px;color:#8697ab">
           <span>显存 ${g.mem_used_mb ? `${(g.mem_used_mb / 1024).toFixed(1)}/${(g.mem_total_mb / 1024).toFixed(1)} GB` : "—"}</span>
           <span>${g.temp_c ? g.temp_c + " °C" : ""} ${g.power_w ? " · " + g.power_w + " W" : ""}</span>
         </div>`;
      host.appendChild(div);
    });
  }

  function renderDisk(disk) {
    $("diskIO").textContent = `R ${num(disk.read_mbps, 1)} / W ${num(disk.write_mbps, 1)} MB/s`;
    const host = $("disk");
    host.innerHTML = "";
    const parts = (disk.partitions || []).slice(0, 4);
    if (!parts.length) {
      host.innerHTML = '<p class="empty">未获取到分区信息</p>';
      return;
    }
    parts.forEach((p) => {
      const div = document.createElement("div");
      div.className = "row";
      div.innerHTML =
        `<span class="name" title="${p.mount}">${p.mount}</span>
         <span class="bar"><span style="width:${p.percent}%"></span></span>
         <span class="val">${num(p.used_gb, 0)} / ${num(p.total_gb, 0)} GB</span>`;
      host.appendChild(div);
    });
  }

  function renderNet(net) {
    $("netIO").textContent = `↓ ${num(net.down_mbps, 2)} / ↑ ${num(net.up_mbps, 2)} MB/s`;
    const host = $("net");
    host.innerHTML = "";
    (net.interfaces || []).slice(0, 4).forEach((nic) => {
      const div = document.createElement("div");
      div.className = "row";
      div.innerHTML = `<span class="name">${nic.name}</span>
        <span class="val">↓ ${num(nic.recv_gb, 1)} GB · ↑ ${num(nic.sent_gb, 1)} GB</span>`;
      host.appendChild(div);
    });
    if (!host.children.length) host.innerHTML = '<p class="empty">未检测到活动网卡</p>';
    chartNet.push({ down: net.down_mbps || 0, up: net.up_mbps || 0 });
  }

  function renderThermal(th) {
    const host = $("thermal");
    $("thermalMax").textContent = th.max_temp_c ? `${th.max_temp_c} °C` : "无传感器";
    host.innerHTML = "";
    (th.temps || []).slice(0, 4).forEach((t) => {
      const div = document.createElement("div");
      div.className = "row";
      div.innerHTML = `<span class="name">${t.label}</span><span class="val">${t.current} °C</span>`;
      host.appendChild(div);
    });
    (th.fans || []).slice(0, 2).forEach((f) => {
      const div = document.createElement("div");
      div.className = "row";
      div.innerHTML = `<span class="name">风扇 ${f.label}</span><span class="val">${f.rpm} RPM</span>`;
      host.appendChild(div);
    });
    if (!host.children.length) host.innerHTML = '<p class="empty">该平台未开放温度/风扇接口</p>';
  }

  function renderProcs(procs) {
    if (!procs) return;
    const fill = (tableId, rows, valueFn) => {
      const tbody = $(tableId).querySelector("tbody");
      tbody.innerHTML = "";
      (rows || []).slice(0, 7).forEach((p) => {
        const tr = document.createElement("tr");
        tr.innerHTML = `<td class="pid">${p.pid}</td><td title="${p.name}">${p.name}</td><td>${valueFn(p)}</td>`;
        tbody.appendChild(tr);
      });
    };
    fill("topCpu", procs.top_cpu, (p) => `${num(p.cpu, 1)}%`);
    fill("topMem", procs.top_mem, (p) => `${num(p.rss_mb, 0)} MB`);
  }

  function renderHost(payload) {
    const host = payload.host || {};
    $("hostLine").textContent =
      `${host.name || "本机"} · ${host.platform || ""} ${host.release || ""} · 已运行 ${duration(payload.uptime_s)}`;
    $("uptimePill").textContent = `运行 ${duration(payload.agent_uptime_s)}`;
  }

  /* ---------------------------------------------------------- 数据流 */
  let lastPayload = null;

  function apply(payload) {
    lastPayload = payload;
    try {
      renderPower(payload.power || {});
      renderCpu(payload.cpu || {}, payload.processes);
      renderMemory(payload.memory || {}, payload.processes);
      renderBattery(payload.power || {});
      renderGpu(payload.gpu || {});
      renderDisk(payload.disk || {});
      renderNet(payload.network || {});
      renderThermal(payload.thermal || {});
      renderProcs(payload.processes);
      renderHost(payload);

      const gpuList = (payload.gpu && payload.gpu.gpus) || [];
      const gpu0 = gpuList[0] || {};
      chartLoad.push({
        cpu: (payload.cpu || {}).percent,
        gpu: gpu0.util_percent,
        mem: (payload.memory || {}).percent,
      });
    } catch (err) {
      console.error("render error", err);
    }
  }

  function setConn(state, text) {
    const el = $("conn");
    el.className = "conn " + state;
    el.querySelector("span").textContent = text;
  }

  function connect() {
    const es = new EventSource("/api/stream");
    es.onopen = () => setConn("live", "实时");
    es.onmessage = (ev) => {
      try {
        apply(JSON.parse(ev.data));
      } catch (err) {
        console.warn("bad payload", err);
      }
    };
    es.onerror = () => {
      setConn("down", "重连中");
    };
    return es;
  }

  async function loadInfo() {
    try {
      const res = await fetch("/api/info");
      const info = await res.json();
      $("platformPill").textContent = info.platform_label || info.platform;
      const fidelityMap = { measured: "功耗·实测", hybrid: "功耗·半实测", estimated: "功耗·估算" };
      const pill = $("fidelityPill");
      pill.textContent = fidelityMap[info.fidelity] || "功耗·未知";
      pill.className = "pill " + (info.fidelity === "estimated" ? "warn" : "accent");
      $("verLabel").textContent = "v" + (info.version || "0.1.0");
      const sel = $("intervalSel");
      const current = String(info.interval || 1);
      if ([...sel.options].some((o) => o.value === current)) sel.value = current;
    } catch (err) {
      console.warn("info failed", err);
    }
  }

  $("intervalSel").addEventListener("change", async (e) => {
    try {
      await fetch("/api/interval", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ interval: Number(e.target.value) }),
      });
    } catch (err) {
      console.warn(err);
    }
  });

  /* ---------------------------------------------------------- Android 原生桥接模式 */
  // APK 内由 JavaScriptInterface 注入 window.PowerLensNative.snapshot()，不走 HTTP / SSE
  const nativeHistory = [];

  function nativeCluster(payload) {
    const pw = payload.power || {};
    const cpu = payload.cpu || {};
    const mem = payload.memory || {};
    const net = payload.network || {};
    const host = payload.host || {};
    const total = Number(pw.total_w || 0);
    const temps = [cpu.temp_c, (payload.thermal || {}).max_temp_c].filter((v) => typeof v === "number");
    const temp = temps.length ? Math.max(...temps) : null;
    const device = {
      key: "self", node_id: "android", name: host.name || "Android 设备", ip: "本机", port: 0,
      platform: "android", platform_label: "Android", version: host.version || "",
      is_self: true, manual: false, online: true, error: null,
      power_w: pw.total_w, power_mode: pw.mode, cpu_percent: cpu.percent,
      mem_percent: mem.percent, mem_used_gb: mem.used_gb, mem_total_gb: mem.total_gb,
      temp_c: temp, today_wh: pw.today_wh, net_down_mbps: net.down_mbps, net_up_mbps: net.up_mbps,
    };
    const byMode = { measured: 0, hybrid: 0, estimated: 0 };
    if (pw.mode in byMode) byMode[pw.mode] = total;
    const summary = {
      devices_total: 1, devices_online: 1, power_total_w: total, power_by_mode: byMode,
      power_estimated_devices: pw.mode === "estimated" ? 1 : 0,
      avg_cpu_percent: cpu.percent, max_cpu_percent: cpu.percent,
      mem_used_gb: mem.used_gb, mem_total_gb: mem.total_gb, mem_percent: mem.percent,
      net_down_mbps: net.down_mbps || 0, net_up_mbps: net.up_mbps || 0,
      today_wh: pw.today_wh || 0, today_cost: pw.today_cost || 0, max_temp_c: temp,
      platforms: { Android: 1 },
    };
    return { enabled: true, native: true, devices: [device], summary, history: nativeHistory.slice() };
  }

  function startNativeMode() {
    setConn("ok", "本机采集中");
    $("intervalSel").style.display = "none";
    $("platformPill").textContent = "Android";
    $("verLabel").textContent = "v0.1.0 · APK";
    const h2 = document.querySelector("#lanCard h2");
    if (h2) h2.textContent = "本机功耗与性能总览";
    const chartLabel = document.querySelector(".lan-chart .mini-label span");
    if (chartLabel) chartLabel.textContent = "本机功耗趋势";
    const fidelityMap = { measured: "功耗·实测", hybrid: "功耗·半实测", estimated: "功耗·估算" };
    let failures = 0;

    const tick = () => {
      try {
        const payload = JSON.parse(window.PowerLensNative.snapshot());
        if (!payload || !payload.power) return;
        apply(payload);
        nativeHistory.push({ ts: payload.ts, power: Number(payload.power.total_w || 0) });
        while (nativeHistory.length > MAX_POINTS) nativeHistory.shift();
        renderCluster(nativeCluster(payload));

        const fp = $("fidelityPill");
        fp.textContent = fidelityMap[payload.power.mode] || "功耗·未知";
        fp.className = "pill " + (payload.power.mode === "estimated" ? "warn" : "accent");
      } catch (err) {
        failures += 1;
        if (failures === 1) console.error("native snapshot failed", err);
      }
    };
    tick();
    setInterval(tick, 1000);
  }

  if (typeof window.PowerLensNative !== "undefined" && window.PowerLensNative && typeof window.PowerLensNative.snapshot === "function") {
    startNativeMode();
  } else {
    pollCluster();
    setInterval(pollCluster, 2000);

    // 首屏先用一次性接口填充，避免 SSE 首帧延迟留白
    fetch("/api/snapshot")
      .then((r) => r.json())
      .then((p) => { if (p && !p.error) apply(p); })
      .catch(() => {})
      .finally(() => {
        loadInfo();
        connect();
      });
  }
})();

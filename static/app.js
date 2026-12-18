function dashboard() {
  return {
    data: null,
    error: "",
    loading: false,
    countdown: 10,
    refreshSeconds: 10,
    updatedAt: null,
    cpuHist: [],
    memHist: [],
    labels: [],
    charts: {},
    timer: null,

    start() {
      this.refresh();
      this.timer = setInterval(() => {
        if (this.loading) return;
        this.countdown -= 1;
        if (this.countdown <= 0) this.refresh();
      }, 1000);
      document.addEventListener("visibilitychange", () => {
        if (!document.hidden) this.refresh();
      });
    },

    async refresh() {
      if (this.loading) return;
      this.loading = true;
      this.countdown = this.refreshSeconds;
      const ctrl = new AbortController();
      const killer = setTimeout(() => ctrl.abort(), 12000);
      try {
        const res = await fetch("/api/status", { signal: ctrl.signal, cache: "no-store" });
        if (!res.ok) throw new Error("HTTP " + res.status);
        this.data = await res.json();
        this.error = "";
        this.updatedAt = Date.now();
        this.refreshSeconds = this.data.refresh_seconds || 10;
        this.countdown = this.refreshSeconds;
        this.pushHistory();
        const title = this.data.summary && this.data.summary.title;
        document.title = "ValidatorWatch · " + (title || "Status");
      } catch (err) {
        this.error = err && err.name === "AbortError"
          ? "The status request timed out. Showing the last reading."
          : "Could not refresh. Showing the last reading.";
        if (!this.data) this.error = "Could not reach /api/status on this machine.";
      } finally {
        clearTimeout(killer);
        this.loading = false;
      }
    },

    summary() { return (this.data && this.data.summary) || { level: "unknown", title: "Starting", headline: "Waiting for the first reading", alerts: [], notes: [] }; },
    level() { return this.summary().level || "unknown"; },
    alerts() { return this.summary().alerts || []; },
    notes() { return this.summary().notes || []; },
    host() { return (this.data && this.data.host) || {}; },
    disks() { return this.host().disks || []; },
    net() { return (this.data && this.data.network) || {}; },
    wan() { return this.net().wan || {}; },
    ddns() { return this.net().ddns || {}; },
    checks() { return (this.net().internet && this.net().internet.checks) || []; },
    containerCards() { return (this.data && this.data.containers && this.data.containers.containers) || []; },
    chain() { return (this.data && this.data.chain) || {}; },

    levelClass(level) {
      if (level === "ok") return "level-ok";
      if (level === "warn") return "level-warn";
      if (level === "crit") return "level-crit";
      return "level-unknown";
    },

    subtitle() {
      const host = this.host();
      if (!this.data) return "Local validator host";
      const lan = (host.lan || []).map((item) => item.address).slice(0, 2).join(" · ");
      return [host.hostname, lan].filter(Boolean).join(" · ") || "Local validator host";
    },

    clockLine() {
      if (!this.updatedAt) return "Waiting for the first reading";
      const stamp = new Date(this.updatedAt).toLocaleTimeString();
      return stamp + " · next " + Math.max(0, this.countdown) + "s";
    },

    pct(value) {
      if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
      return Number(value).toFixed(1) + "%";
    },

    rate(bps) {
      if (bps === null || bps === undefined || Number.isNaN(Number(bps))) return "measuring…";
      let value = Math.max(0, Number(bps));
      const units = ["B/s", "KB/s", "MB/s", "GB/s"];
      let index = 0;
      while (value >= 1024 && index < units.length - 1) {
        value /= 1024;
        index += 1;
      }
      const digits = value >= 10 || index === 0 ? 0 : 1;
      return value.toFixed(digits) + " " + units[index];
    },

    memLine() {
      const mem = this.host().memory || {};
      if (!mem.used_label) return "—";
      return mem.used_label + " of " + (mem.total_label || "—");
    },

    diskLevel() {
      const rows = this.disks().filter((disk) => disk.scope === "host");
      const ranks = { crit: 3, warn: 2, unknown: 1, ok: 0 };
      let best = "unknown";
      for (const disk of rows) {
        if ((ranks[disk.level] || 0) > (ranks[best] || 0)) best = disk.level;
      }
      return rows.length ? best : "unknown";
    },

    diskFree(disk) {
      if (disk.free_pct === null || disk.free_pct === undefined) return "—";
      return disk.free_pct + "% free";
    },

    diskHint(disk) {
      if (!disk.free_label) return disk.label || "";
      return disk.free_label + " free · " + (disk.used_pct ?? "—") + "% used";
    },

    loadLine() {
      const load = this.host().load || {};
      if (load.m1 === null || load.m1 === undefined) return "—";
      const cpus = load.cpu_count ? " / " + load.cpu_count : "";
      return load.m1 + cpus;
    },

    wanLine() {
      const wan = this.wan();
      if (!wan.ip) return wan.error || "Lookup has not succeeded yet";
      const via = wan.source ? "via " + wan.source : "public address";
      return wan.stale ? via + " · last known" : via;
    },

    shortWhen(iso) {
      const when = new Date(iso);
      if (Number.isNaN(when.getTime())) return "";
      const sameDay = when.toDateString() === new Date().toDateString();
      if (sameDay) return when.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
      return when.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
    },

    wanHistory() {
      const wan = this.wan();
      if (!wan.ip || !wan.stable_since) return "";
      if (wan.previous && wan.changed_at) {
        const when = this.shortWhen(wan.changed_at);
        return when ? "Changed from " + wan.previous + " at " + when : "Changed from " + wan.previous;
      }
      const since = this.shortWhen(wan.stable_since);
      return since ? "Unchanged since " + since : "";
    },

    ddnsPill() {
      const ddns = this.ddns();
      if (!ddns.configured) return false;
      if (ddns.level === "ok" || ddns.level === "warn") return true;
      return Boolean(ddns.error);
    },

    ddnsText() {
      const ddns = this.ddns();
      const name = ddns.hostname || "DDNS";
      if (ddns.level === "ok") return name + " match";
      if (ddns.level === "warn") return name + " mismatch";
      return name + " DNS failed";
    },

    onlineWord() {
      const internet = this.net().internet || {};
      if (internet.online === true && internet.level === "ok") return "Online";
      if (internet.online === true) return "Degraded";
      if (internet.level === "crit") return "Offline";
      return "Unknown";
    },

    checkLevel(item) {
      if (!item.ok) return "crit";
      if ((item.latency_ms || 0) >= 500) return "warn";
      return "ok";
    },

    checkText(item) {
      if (!item.ok) return item.name + " down";
      return item.name + " " + item.latency_ms + " ms";
    },

    containerMeta(card) {
      const parts = [];
      if (card.restart_count !== null && card.restart_count !== undefined) {
        parts.push(card.restart_count + " restarts");
      }
      if (card.error_lines) parts.push(card.error_lines + " error lines");
      if (card.image) parts.push(card.image);
      return parts.join(" · ");
    },

    chainLevel(part) {
      const level = (part && part.level) || "unknown";
      if (part && part.inbound_warn && level === "ok") return "warn";
      return level;
    },

    peerLine(part) {
      if (!part || part.peers === null || part.peers === undefined) return "Peers: unknown";
      const inbound = part.peers_inbound;
      const outbound = part.peers_outbound;
      if (inbound === null || inbound === undefined || outbound === null || outbound === undefined) {
        return "Peers: " + part.peers;
      }
      return "Peers: " + part.peers + " (in: " + inbound + " / out: " + outbound + ")";
    },

    portLine(part) {
      const ports = (part && part.p2p_ports) || [];
      if (!ports.length) return "";
      return ports.length > 1 ? "P2P ports " + ports.join(" / ") : "P2P port " + ports[0];
    },

    word(part) {
      if (!part || part.configured === false) return "Off";
      if (part.level === "ok") return "OK";
      if (part.level === "warn") return "Check";
      if (part.level === "crit") return "Down";
      return "Unknown";
    },

    chainFigure(value, prefix) {
      if (value === null || value === undefined) return "—";
      return prefix + " " + value;
    },

    mevFigure() {
      const mev = this.chain().mev || {};
      if (mev.configured === false) return "Off";
      if (mev.status_code === 200 || mev.status_code === 204) return "OK";
      if (mev.status_code) return "HTTP " + mev.status_code;
      return "—";
    },

    versionLine() {
      const version = this.data && this.data.version;
      return version ? "ValidatorWatch " + version : "";
    },

    pushHistory() {
      const cpu = this.host().cpu ? this.host().cpu.percent : null;
      const mem = this.host().memory ? this.host().memory.percent : null;
      this.labels.push("");
      this.cpuHist.push(cpu === undefined ? null : cpu);
      this.memHist.push(mem === undefined ? null : mem);
      while (this.labels.length > 36) {
        this.labels.shift();
        this.cpuHist.shift();
        this.memHist.shift();
      }
      this.$nextTick(() => {
        this.draw("cpuChart", this.cpuHist, "#00b4ff");
        this.draw("memChart", this.memHist, "#0080ff");
      });
    },

    draw(refName, values, color) {
      const canvas = this.$refs[refName];
      if (!canvas || !window.Chart) return;
      if (!this.charts[refName]) {
        this.charts[refName] = new window.Chart(canvas, {
          type: "line",
          data: {
            labels: this.labels.slice(),
            datasets: [{
              data: values.slice(),
              borderColor: color,
              backgroundColor: color + "33",
              fill: true,
              tension: 0.35,
              pointRadius: 0,
              borderWidth: 2,
              spanGaps: true,
            }],
          },
          options: {
            animation: false,
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { display: false }, tooltip: { enabled: false } },
            scales: {
              x: { display: false },
              y: { display: false, min: 0, max: 100 },
            },
          },
        });
        return;
      }
      const chart = this.charts[refName];
      chart.data.labels = this.labels.slice();
      chart.data.datasets[0].data = values.slice();
      chart.update();
    },
  };
}

window.dashboard = dashboard;

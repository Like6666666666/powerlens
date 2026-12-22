package com.powerlens.app;

import android.app.ActivityManager;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.net.TrafficStats;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Debug;
import android.os.Process;
import android.os.StatFs;
import android.os.SystemClock;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileReader;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;

/**
 * Android 侧采集器：只使用系统公开 API + /proc + /sys，不需要任何权限、不联网。
 * 输出结构与桌面端 /api/snapshot 完全一致，前端 app.js 的 Android 桥接模式直接消费。
 *
 * 功耗口径：
 *   measured  —— 电池放电时用 |电压(mV) × 电流(µA)| 得到整机功率，分项按模型比例拆分
 *   estimated —— 充电中或读不到电流时，用 SoC TDP(8W) 活动因子模型估算
 */
public class SnapshotCollector {
    private static final double GB = 1024.0 * 1024.0 * 1024.0;
    private static final double PRICE = 0.6;       // 元/kWh，与桌面端默认一致
    private static final String VERSION = "0.1.0";
    private static final String TAG = "powerlens";

    private final Context context;
    private final SharedPreferences prefs;
    private final long agentStartMs = SystemClock.elapsedRealtime();

    // CPU 差值状态
    private long prevCpuTotal = -1;
    private long prevCpuIdle = -1;
    private double lastCpuPercent = 0;
    private final List<Long> prevCoreTotal = new ArrayList<Long>();
    private final List<Long> prevCoreIdle = new ArrayList<Long>();
    private final List<Double> lastCorePercents = new ArrayList<Double>();
    private int coreCount = 0;

    // 网络差值状态
    private long prevRx = -1;
    private long prevTx = -1;
    private double lastDownMbps = 0;
    private double lastUpMbps = 0;

    // 能耗累计
    private double sessionWh = 0;
    private double todayWh = 0;
    private double lifetimeWh = 0;
    private String todayDate = "";
    private long lastEnergySave = 0;
    private long prevTickElapsed = 0;

    public SnapshotCollector(Context ctx) {
        this.context = ctx.getApplicationContext();
        this.prefs = this.context.getSharedPreferences(TAG, Context.MODE_PRIVATE);
        this.todayDate = LocalDate.now().toString();
        String storedDate = prefs.getString("date", "");
        todayWh = storedDate.equals(todayDate) ? parseDouble(prefs.getString("today_wh", "0"), 0) : 0;
        lifetimeWh = parseDouble(prefs.getString("lifetime_wh", "0"), 0);
        // 预热一帧，避免首屏 CPU 恒为 0
        readCpu();
    }

    // ================================================================== 主入口
    public synchronized String snapshot() {
        try {
            long nowMs = System.currentTimeMillis();
            long elapsed = SystemClock.elapsedRealtime();
            double dt = prevTickElapsed == 0 ? 0 : (elapsed - prevTickElapsed) / 1000.0;
            prevTickElapsed = elapsed;

            readCpu();
            BatteryInfo batt = readBattery();

            // ---------------- 内存 ----------------
            ActivityManager am = (ActivityManager) context.getSystemService(Context.ACTIVITY_SERVICE);
            double memTotalGb = 0, memAvailGb = 0, memUsedGb = 0, memPct = 0;
            if (am != null) {
                ActivityManager.MemoryInfo mi = new ActivityManager.MemoryInfo();
                am.getMemoryInfo(mi);
                memTotalGb = mi.totalMem / GB;
                memAvailGb = mi.availMem / GB;
                memUsedGb = Math.max(0, memTotalGb - memAvailGb);
                memPct = memTotalGb > 0 ? clamp(memUsedGb / memTotalGb * 100.0, 100) : 0;
            }
            double[] swapKb = readSwapKb();

            // ---------------- 磁盘 ----------------
            double diskTotalGb = 0, diskUsedGb = 0, diskPct = 0;
            try {
                StatFs fs = new StatFs(context.getFilesDir().getAbsolutePath());
                long total = fs.getTotalBytes();
                long avail = fs.getAvailableBytes();
                diskTotalGb = total / GB;
                diskUsedGb = Math.max(0, total - avail) / GB;
                diskPct = total > 0 ? (total - avail) * 100.0 / total : 0;
            } catch (Throwable ignored) {
            }

            // ---------------- 网络 ----------------
            long rx = TrafficStats.getTotalRxBytes();
            long tx = TrafficStats.getTotalTxBytes();
            double down = 0, up = 0, rxGb = 0, txGb = 0;
            if (rx >= 0 && tx >= 0) {
                rxGb = rx / GB;
                txGb = tx / GB;
                if (prevRx >= 0 && dt > 0) {
                    long drx = rx - prevRx, dtx = tx - prevTx;
                    if (drx >= 0 && dtx >= 0) {
                        down = drx / dt / 1048576.0;
                        up = dtx / dt / 1048576.0;
                    }
                }
                prevRx = rx;
                prevTx = tx;
            }
            lastDownMbps = round2(down);
            lastUpMbps = round2(up);

            // ---------------- 温度 / 频率 ----------------
            JSONArray tempsArr = new JSONArray();
            double maxTemp = readThermal(tempsArr);
            Double tempC = Double.isNaN(maxTemp) ? null : round1(maxTemp);

            long curKhz = readLongFile("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq");
            long maxKhz = readLongFile("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq");
            Double freqMhz = curKhz > 0 ? (double) Math.round(curKhz / 1000.0) : null;
            Double freqMaxMhz = maxKhz > 0 ? (double) Math.round(maxKhz / 1000.0) : null;

            int threads = coreCount > 0 ? coreCount : Runtime.getRuntime().availableProcessors();

            // ---------------- 功耗 ----------------
            double tdp = 8.0;
            double util = clamp(lastCpuPercent / 100.0, 1.0);
            double cpuW = tdp * (0.10 + 0.90 * Math.pow(util, 1.15));
            double dramW = Math.min(0.32 * memUsedGb, 6.0);
            double storageW = 0.30;
            double networkW = Math.min(2.0, 0.15 + 0.50 * (lastDownMbps + lastUpMbps));
            double displayW = 2.2;   // 应用在前台，屏幕点亮
            double baseW = 1.3;
            double estTotal = cpuW + dramW + storageW + networkW + displayW + baseW;

            boolean discharging = "Discharging".equals(batt.state);
            boolean measured = discharging && batt.watts != null && batt.watts > 0.3;
            double total;
            double scale;
            String mode, source, note;
            double confidence;
            if (measured) {
                total = batt.watts;
                mode = "measured";
                source = "battery";
                confidence = 0.9;
                scale = estTotal > 0 ? total / estTotal : 1.0;
                note = "整机功率来自电池放电（电压×电流），各分项按模型比例拆分";
            } else {
                total = estTotal;
                mode = "estimated";
                source = "model";
                confidence = 0.45;
                scale = 1.0;
                note = batt.plugged
                        ? "正在接电/充电，无法用电池放电反推整机功耗，显示模型估算"
                        : "未读取到电池电流，显示模型估算";
            }
            total = round2(total);
            double bCpu = round2(cpuW * scale), bDram = round2(dramW * scale);
            double bStorage = round2(storageW * scale), bNetwork = round2(networkW * scale);
            double bDisplay = round2(displayW * scale), bBase = round2(baseW * scale);

            accumulateEnergy(total, dt);
            Double runtimeMin = null;
            if (discharging && batt.energyNowWh != null && total > 0) {
                runtimeMin = (double) Math.round(batt.energyNowWh / total * 60.0);
            }

            // ---------------- 自身进程 ----------------
            double ownRssMb = 0;
            try {
                Debug.MemoryInfo dmi = new Debug.MemoryInfo();
                Debug.getMemoryInfo(dmi);
                ownRssMb = round1(dmi.getTotalPss() / 1024.0);
            } catch (Throwable ignored) {
            }
            double ownMemPct = memTotalGb > 0 ? round1(ownRssMb / 1024.0 / memTotalGb * 100.0) : 0;
            JSONObject selfProc = new JSONObject();
            selfProc.put("pid", Process.myPid());
            selfProc.put("name", "PowerLens");
            selfProc.put("cpu", 0.0);
            selfProc.put("mem", ownMemPct);
            selfProc.put("rss_mb", ownRssMb);
            selfProc.put("user", "app");
            JSONArray selfList = new JSONArray();
            selfList.put(selfProc);

            // ---------------- 组装 JSON ----------------
            JSONObject root = new JSONObject();
            root.put("ts", nowMs);
            root.put("iso", OffsetDateTime.now().format(DateTimeFormatter.ISO_OFFSET_DATE_TIME));
            root.put("uptime_s", (double) Math.round(elapsed / 1000.0));
            root.put("agent_uptime_s", round1((elapsed - agentStartMs) / 1000.0));

            JSONObject cpu = new JSONObject();
            cpu.put("percent", round1(lastCpuPercent));
            JSONArray perCore = new JSONArray();
            for (Double v : lastCorePercents) perCore.put(round1(v));
            cpu.put("per_core", perCore);
            cpu.put("cores", threads);
            cpu.put("threads", threads);
            cpu.put("freq_mhz", freqMhz == null ? JSONObject.NULL : freqMhz);
            cpu.put("freq_max_mhz", freqMaxMhz == null ? JSONObject.NULL : freqMaxMhz);
            cpu.put("load", JSONObject.NULL);
            cpu.put("temp_c", tempC == null ? JSONObject.NULL : tempC);
            cpu.put("model", socModel());
            root.put("cpu", cpu);

            double swapTotalGb = swapKb[0] / 1048576.0;
            double swapUsedGb = Math.max(0, swapKb[0] - swapKb[1]) / 1048576.0;
            JSONObject mem = new JSONObject();
            mem.put("total_gb", round2(memTotalGb));
            mem.put("used_gb", round2(memUsedGb));
            mem.put("available_gb", round2(memAvailGb));
            mem.put("percent", round1(memPct));
            mem.put("swap_percent", swapTotalGb > 0 ? round1(swapUsedGb / swapTotalGb * 100.0) : 0.0);
            mem.put("swap_used_gb", round2(swapUsedGb));
            mem.put("swap_total_gb", round2(swapTotalGb));
            root.put("memory", mem);

            JSONObject disk = new JSONObject();
            JSONObject part = new JSONObject();
            part.put("device", "data");
            part.put("mount", "/data");
            part.put("total_gb", round1(diskTotalGb));
            part.put("used_gb", round1(diskUsedGb));
            part.put("percent", round1(diskPct));
            JSONArray parts = new JSONArray();
            parts.put(part);
            disk.put("partitions", parts);
            disk.put("read_mbps", 0.0);
            disk.put("write_mbps", 0.0);
            disk.put("read_iops", 0.0);
            disk.put("write_iops", 0.0);
            disk.put("total_gb", round1(diskTotalGb));
            disk.put("used_gb", round1(diskUsedGb));
            disk.put("percent", round1(diskPct));
            root.put("disk", disk);

            JSONObject network = new JSONObject();
            network.put("up_mbps", lastUpMbps);
            network.put("down_mbps", lastDownMbps);
            network.put("sent_gb", round2(txGb));
            network.put("recv_gb", round2(rxGb));
            JSONObject nic = new JSONObject();
            nic.put("name", "全部网络");
            nic.put("up_mbps", lastUpMbps);
            nic.put("down_mbps", lastDownMbps);
            nic.put("sent_gb", round2(txGb));
            nic.put("recv_gb", round2(rxGb));
            JSONArray nics = new JSONArray();
            nics.put(nic);
            network.put("interfaces", nics);
            root.put("network", network);

            JSONObject gpu = new JSONObject();
            gpu.put("available", false);
            gpu.put("source", JSONObject.NULL);
            gpu.put("gpus", new JSONArray());
            gpu.put("note", "Android 未开放 GPU 利用率接口，仅显示整机功耗。");
            gpu.put("hint", false);
            gpu.put("processes", new JSONArray());
            root.put("gpu", gpu);

            JSONObject thermal = new JSONObject();
            thermal.put("temps", tempsArr);
            thermal.put("fans", new JSONArray());
            thermal.put("max_temp_c", tempC == null ? JSONObject.NULL : tempC);
            root.put("thermal", thermal);

            JSONObject processes = new JSONObject();
            processes.put("count", 1);
            processes.put("top_cpu", selfList);
            processes.put("top_mem", selfList);
            root.put("processes", processes);

            JSONObject breakdown = new JSONObject();
            breakdown.put("cpu", bCpu);
            breakdown.put("gpu", 0.0);
            breakdown.put("dram", bDram);
            breakdown.put("storage", bStorage);
            breakdown.put("network", bNetwork);
            breakdown.put("display", bDisplay);
            breakdown.put("base", bBase);

            JSONObject battery = new JSONObject();
            battery.put("available", batt.present);
            battery.put("source", "android");
            battery.put("percent", batt.percent == null ? JSONObject.NULL : batt.percent);
            battery.put("state", batt.state);
            battery.put("plugged", batt.plugged);
            battery.put("watts", batt.watts == null ? JSONObject.NULL : batt.watts);
            battery.put("energy_now_wh", batt.energyNowWh == null ? JSONObject.NULL : batt.energyNowWh);
            battery.put("energy_full_wh", batt.energyFullWh == null ? JSONObject.NULL : batt.energyFullWh);

            JSONObject rapl = new JSONObject();
            rapl.put("available", false);
            rapl.put("package_w", JSONObject.NULL);

            JSONObject power = new JSONObject();
            power.put("total_w", total);
            power.put("breakdown", breakdown);
            power.put("cpu_w", bCpu);
            power.put("gpu_w", 0.0);
            power.put("other_w", round2(total - bCpu));
            power.put("source", source);
            power.put("mode", mode);
            power.put("confidence", confidence);
            power.put("measured", measured);
            power.put("cpu_measured", false);
            power.put("tdp_model", tdp);
            power.put("calibration", 1.0);
            power.put("note", note);
            power.put("rapl", rapl);
            power.put("battery", battery);
            power.put("battery_present", batt.present);
            power.put("runtime_min", runtimeMin == null ? JSONObject.NULL : runtimeMin);
            power.put("session_wh", round3(sessionWh));
            power.put("today_wh", round3(todayWh));
            power.put("lifetime_wh", round2(lifetimeWh));
            power.put("session_cost", round4(sessionWh / 1000.0 * PRICE));
            power.put("today_cost", round4(todayWh / 1000.0 * PRICE));
            power.put("energy_available", true);
            power.put("session_min", round1((elapsed - agentStartMs) / 60000.0));
            root.put("power", power);

            JSONObject host = new JSONObject();
            String maker = Build.MANUFACTURER == null ? "" : Build.MANUFACTURER;
            if (maker.length() > 0) {
                maker = Character.toUpperCase(maker.charAt(0)) + maker.substring(1);
            }
            host.put("name", (maker + " " + Build.MODEL).trim());
            host.put("platform", "Android");
            host.put("platform_id", "android");
            host.put("release", Build.VERSION.RELEASE == null ? "" : Build.VERSION.RELEASE);
            host.put("machine", Build.SUPPORTED_ABIS.length > 0 ? Build.SUPPORTED_ABIS[0] : "");
            host.put("version", VERSION);
            root.put("host", host);

            return root.toString();
        } catch (Throwable t) {
            return "{}";
        }
    }

    // ================================================================== CPU
    private static class CpuTimes {
        long total;
        long idle;
    }

    private static CpuTimes parseCpuLine(String line) {
        String[] p = line.trim().split("\\s+");
        if (p.length < 5) return null;
        CpuTimes t = new CpuTimes();
        int n = Math.min(p.length, 9); // user nice system idle iowait irq softirq steal
        for (int i = 1; i < n; i++) {
            t.total += parseLong(p[i]);
        }
        t.idle = parseLong(p[4]) + (p.length > 5 ? parseLong(p[5]) : 0);
        return t;
    }

    private void readCpu() {
        BufferedReader br = null;
        try {
            br = new BufferedReader(new FileReader("/proc/stat"));
            String line;
            CpuTimes agg = null;
            List<CpuTimes> cores = new ArrayList<CpuTimes>();
            while ((line = br.readLine()) != null) {
                if (!line.startsWith("cpu")) {
                    if (agg != null) break;
                    continue;
                }
                if (line.startsWith("cpu ")) {
                    agg = parseCpuLine(line);
                } else if (line.length() > 3 && Character.isDigit(line.charAt(3))) {
                    CpuTimes c = parseCpuLine(line);
                    if (c != null) cores.add(c);
                }
            }
            if (agg != null) {
                if (prevCpuTotal >= 0 && agg.total > prevCpuTotal) {
                    long dt = agg.total - prevCpuTotal;
                    long di = agg.idle - prevCpuIdle;
                    lastCpuPercent = clamp((dt - di) * 100.0 / dt, 100);
                }
                prevCpuTotal = agg.total;
                prevCpuIdle = agg.idle;
            }
            if (!cores.isEmpty()) {
                int n = cores.size();
                lastCorePercents.clear();
                if (prevCoreTotal.size() == n) {
                    for (int i = 0; i < n; i++) {
                        long dt = cores.get(i).total - prevCoreTotal.get(i);
                        long di = cores.get(i).idle - prevCoreIdle.get(i);
                        lastCorePercents.add(dt > 0 ? clamp((dt - di) * 100.0 / dt, 100) : 0.0);
                    }
                } else {
                    for (int i = 0; i < n; i++) lastCorePercents.add(0.0);
                }
                prevCoreTotal.clear();
                prevCoreIdle.clear();
                for (CpuTimes c : cores) {
                    prevCoreTotal.add(c.total);
                    prevCoreIdle.add(c.idle);
                }
                coreCount = n;
            }
        } catch (Throwable ignored) {
            // 部分 ROM 限制 /proc/stat，保留上一次读数
        } finally {
            if (br != null) {
                try {
                    br.close();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    private static String socModel() {
        String hw = Build.HARDWARE == null ? "" : Build.HARDWARE;
        if (Build.VERSION.SDK_INT >= 31 && Build.SOC_MODEL != null && Build.SOC_MODEL.length() > 0) {
            return Build.SOC_MODEL + (hw.length() > 0 ? " · " + hw : "");
        }
        return hw.length() > 0 ? hw : (Build.BOARD == null ? "Android SoC" : Build.BOARD);
    }

    // ================================================================== 电池
    private static class BatteryInfo {
        Double percent;
        String state = "Unknown";
        boolean plugged = false;
        Double watts;
        Double energyNowWh;
        Double energyFullWh;
        boolean present = false;
    }

    private BatteryInfo readBattery() {
        BatteryInfo b = new BatteryInfo();
        try {
            Intent intent = context.registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            BatteryManager bm = (BatteryManager) context.getSystemService(Context.BATTERY_SERVICE);
            int voltageMv = 0;
            int status = BatteryManager.BATTERY_STATUS_UNKNOWN;
            if (intent != null) {
                voltageMv = intent.getIntExtra(BatteryManager.EXTRA_VOLTAGE, 0);
                status = intent.getIntExtra(BatteryManager.EXTRA_STATUS, BatteryManager.BATTERY_STATUS_UNKNOWN);
                int level = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
                int scale = intent.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
                if (level >= 0 && scale > 0) {
                    b.percent = round1(level * 100.0 / scale);
                }
            }
            if (bm != null && b.percent == null) {
                int cap = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY);
                if (cap >= 0 && cap <= 100) b.percent = (double) cap;
            }
            if (status == BatteryManager.BATTERY_STATUS_CHARGING) b.state = "Charging";
            else if (status == BatteryManager.BATTERY_STATUS_DISCHARGING) b.state = "Discharging";
            else if (status == BatteryManager.BATTERY_STATUS_FULL) b.state = "Full";
            else if (status == BatteryManager.BATTERY_STATUS_NOT_CHARGING) b.state = "Not charging";
            b.plugged = status == BatteryManager.BATTERY_STATUS_CHARGING
                    || status == BatteryManager.BATTERY_STATUS_FULL
                    || status == BatteryManager.BATTERY_STATUS_NOT_CHARGING;

            if (bm != null) {
                int curUa = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CURRENT_NOW);
                if (voltageMv > 0 && curUa != Integer.MIN_VALUE && curUa != 0 && Math.abs(curUa) < 20000000) {
                    double w = Math.abs(voltageMv / 1000.0 * curUa / 1000000.0);
                    if (w > 0.05 && w < 300) b.watts = round2(w);
                }
                int chargeUah = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CHARGE_COUNTER);
                if (chargeUah != Integer.MIN_VALUE && chargeUah > 0 && voltageMv > 0) {
                    double wh = chargeUah / 1000000.0 * (voltageMv / 1000.0);
                    b.energyNowWh = round2(wh);
                    if (b.percent != null && b.percent > 1) {
                        b.energyFullWh = round2(wh / (b.percent / 100.0));
                    }
                }
            }
            b.present = b.percent != null;
        } catch (Throwable ignored) {
        }
        return b;
    }

    // ================================================================== 温度
    private double readThermal(JSONArray tempsArr) {
        double max = Double.NaN;
        try {
            File dir = new File("/sys/class/thermal");
            File[] zones = dir.listFiles();
            if (zones == null) return max;
            Arrays.sort(zones, new Comparator<File>() {
                @Override
                public int compare(File a, File b) {
                    return a.getName().compareTo(b.getName());
                }
            });
            int count = 0;
            for (File z : zones) {
                if (!z.getName().startsWith("thermal_zone")) continue;
                String raw = readText(new File(z, "temp"));
                if (raw == null) continue;
                double t;
                try {
                    t = Double.parseDouble(raw.trim());
                } catch (NumberFormatException e) {
                    continue;
                }
                if (t > 200) t /= 1000.0;
                if (t < -40 || t > 150) continue;
                if (Double.isNaN(max) || t > max) max = t;
                if (count < 8) {
                    String type = readText(new File(z, "type"));
                    JSONObject o = new JSONObject();
                    o.put("group", "thermal_zone");
                    o.put("label", type != null && type.trim().length() > 0 ? type.trim() : z.getName());
                    o.put("current", round1(t));
                    o.put("high", JSONObject.NULL);
                    o.put("critical", JSONObject.NULL);
                    tempsArr.put(o);
                    count++;
                }
            }
        } catch (Throwable ignored) {
        }
        return max;
    }

    // ================================================================== 能耗
    private void accumulateEnergy(double totalW, double dt) {
        if (dt > 0 && dt < 60) {
            double wh = totalW * dt / 3600.0;
            sessionWh += wh;
            todayWh += wh;
            lifetimeWh += wh;
        }
        String today = LocalDate.now().toString();
        if (!today.equals(todayDate)) {
            todayDate = today;
            todayWh = 0;
            sessionWh = sessionWh; // session 不跨天清零，与桌面端一致
        }
        long elapsed = SystemClock.elapsedRealtime();
        if (elapsed - lastEnergySave > 30000) {
            lastEnergySave = elapsed;
            prefs.edit()
                    .putString("date", todayDate)
                    .putString("today_wh", String.valueOf(todayWh))
                    .putString("lifetime_wh", String.valueOf(lifetimeWh))
                    .apply();
        }
    }

    // ================================================================== 小工具
    private static double[] readSwapKb() {
        double[] out = new double[]{0, 0};
        BufferedReader br = null;
        try {
            br = new BufferedReader(new FileReader("/proc/meminfo"));
            String line;
            while ((line = br.readLine()) != null) {
                if (line.startsWith("SwapTotal:")) {
                    out[0] = parseMemKb(line);
                } else if (line.startsWith("SwapFree:")) {
                    out[1] = parseMemKb(line);
                    break;
                }
            }
        } catch (Throwable ignored) {
        } finally {
            if (br != null) {
                try {
                    br.close();
                } catch (Throwable ignored) {
                }
            }
        }
        return out;
    }

    private static double parseMemKb(String line) {
        String[] p = line.trim().split("\\s+");
        return p.length >= 2 ? parseLong(p[1]) : 0;
    }

    private static String readText(File f) {
        BufferedReader br = null;
        try {
            br = new BufferedReader(new FileReader(f));
            return br.readLine();
        } catch (Throwable ignored) {
            return null;
        } finally {
            if (br != null) {
                try {
                    br.close();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    private static long readLongFile(String path) {
        String raw = readText(new File(path));
        if (raw == null) return 0;
        return parseLong(raw.trim());
    }

    private static long parseLong(String s) {
        try {
            return Long.parseLong(s.trim());
        } catch (Throwable ignored) {
            return 0;
        }
    }

    private static double parseDouble(String s, double def) {
        try {
            return Double.parseDouble(s);
        } catch (Throwable ignored) {
            return def;
        }
    }

    private static double clamp(double v, double max) {
        return clamp(v, 0.0, max);
    }

    private static double clamp(double v, double min, double max) {
        if (Double.isNaN(v)) return min;
        return Math.max(min, Math.min(max, v));
    }

    private static double round1(double v) {
        return Math.round(v * 10.0) / 10.0;
    }

    private static double round2(double v) {
        return Math.round(v * 100.0) / 100.0;
    }

    private static double round3(double v) {
        return Math.round(v * 1000.0) / 1000.0;
    }

    private static double round4(double v) {
        return Math.round(v * 10000.0) / 10000.0;
    }
}
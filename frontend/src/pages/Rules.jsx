import React, { useEffect, useState } from "react";
import { api } from "../api";

export default function Rules() {
  const [rules, setRules] = useState(null);
  const [err, setErr] = useState("");
  const load = () => api("/钟规").then(setRules).catch((e) => setErr(String(e.message || e)));
  useEffect(() => { load(); }, []);
  if (!rules) return <div><h1>钟规</h1>{err && <div className="err">{err}</div>}</div>;
  return (
    <div>
      <h1>钟规</h1>
      <div className="card" style={{ marginTop: "0.8rem" }}>
        <div className="mono">默认模式 {rules.default_mode}</div>
        <div className="mono">步进阈值 {rules.step_threshold_ms} ms</div>
        <div className="mono">拧速 {rules.slew_rate_ppm} ppm</div>
        <div className="mono">写戳跟随 {rules.stamp_follow}</div>
        <div className="mono">收口口径 {rules.close_policy}</div>
        <div className="row">
          <button onClick={() => api("/钟规", { method: "PATCH", body: JSON.stringify({ stamp_follow: rules.stamp_follow === "跟新钟" ? "跟旧钟" : "跟新钟" }) }).then(load).catch((e) => setErr(String(e.message || e)))}>切换写戳跟随</button>
          <button onClick={() => api("/钟规", { method: "PATCH", body: JSON.stringify({ default_mode: rules.default_mode === "缓变" ? "步进" : "缓变" }) }).then(load).catch((e) => setErr(String(e.message || e)))}>切换默认模式</button>
          <button className="primary" onClick={() => api("/钟规", { method: "PATCH", body: JSON.stringify({ close_policy: rules.close_policy === "停现" ? "补齐" : "停现" }) }).then(load).catch((e) => setErr(String(e.message || e)))}>切换收口口径（停现/补齐）</button>
        </div>
        <p className="muted" style={{ marginTop: "0.6rem" }}>
          停现：收口不碰 local，剩余保留、不留拨表痕。补齐：收口一跳到目标，剩余归零，写一条「收口补齐」拨表痕。
          两口径互斥，未拧完就收口时本地钟相对目标只认这一种落点。
        </p>
      </div>
      {err && <div className="err">{err}</div>}
    </div>
  );
}

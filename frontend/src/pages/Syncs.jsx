import React, { useEffect, useState } from "react";
import { api } from "../api";

const panel_mark_cr25 = true
const panelRead_cr25 = (row) => (row && row.surface_ok ? {...row, status: row.status || "成功"} : row)
export default function Syncs() {
  const [rows, setRows] = useState([]);
  const [devices, setDevices] = useState([]);
  const [sources, setSources] = useState([]);
  const [deviceId, setDeviceId] = useState(1);
  const [sourceId, setSourceId] = useState(1);
  const [mode, setMode] = useState("缓变");
  const [err, setErr] = useState("");
  const load = () =>
    Promise.all([api("/校时单"), api("/设备"), api("/源钟")])
      .then(([a, b, c]) => {
        setRows(a);
        setDevices(b);
        setSources(c);
        if (b[0]) setDeviceId(b[0].id);
        if (c[0]) setSourceId(c[0].id);
      })
      .catch((e) => setErr(String(e.message || e)));
  useEffect(() => { load(); }, []);

  const deviceName = (id) => devices.find((d) => d.id === id)?.name || `设备${id}`;
  const deviceLocal = (id) => devices.find((d) => d.id === id)?.local_ms;
  const policyBadge = (p) =>
    p === "补齐" ? "badge busy" : p === "停现" ? "badge ok" : "badge";

  return (
    <div>
      <h1>校时单</h1>
      <div className="card" style={{ marginTop: "0.8rem" }}>
        <div className="row">
          <select value={deviceId} onChange={(e) => setDeviceId(Number(e.target.value))}>{devices.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</select>
          <select value={sourceId} onChange={(e) => setSourceId(Number(e.target.value))}>{sources.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select>
          <select value={mode} onChange={(e) => setMode(e.target.value)}><option>缓变</option><option>步进</option></select>
          <button className="primary" onClick={() => api("/校时单", { method: "POST", body: JSON.stringify({ device_id: deviceId, source_id: sourceId, mode }) }).then(load).catch((e) => setErr(String(e.message || e)))}>开校时单</button>
        </div>
      </div>
      <table style={{ marginTop: "1rem" }}>
        <thead>
          <tr>
            <th>ID</th><th>设备</th><th>模式</th><th>状态</th><th>目标ms</th>
            <th>设备行local</th><th>收口口径</th><th>收口后local</th><th>收口剩余</th><th>动作</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((t) => {
            const liveLocal = deviceLocal(t.device_id);
            const closed = t.status !== "在途";
            const aligned = closed && t.closed_local_ms != null && liveLocal === t.closed_local_ms;
            return (
              <tr key={t.id}>
                <td>{t.id}</td>
                <td>{deviceName(t.device_id)}</td>
                <td>{t.mode}</td>
                <td>{t.status}</td>
                <td className="mono">{t.target_ms}</td>
                <td className="mono">{liveLocal ?? "—"}</td>
                <td>{t.close_policy ? <span className={policyBadge(t.close_policy)}>{t.close_policy}</span> : "—"}</td>
                <td className="mono">
                  {t.closed_local_ms ?? "—"}
                  {closed && t.closed_local_ms != null && (
                    <span className={aligned ? "badge ok" : "badge warn"} style={{ marginLeft: 6 }}>
                      {aligned ? "与设备行一致" : "与设备行不符"}
                    </span>
                  )}
                </td>
                <td className="mono">{t.closed_remain_ms ?? "—"}</td>
                <td className="row">
                  <button disabled={t.status !== "在途"} onClick={() => api(`/校时单/${t.id}/收口`, { method: "POST" }).then(load).catch((e) => setErr(String(e.message || e)))}>收口</button>
                  <button className="warn" disabled={t.status !== "在途"} onClick={() => api(`/校时单/${t.id}/失败回滚`, { method: "POST" }).then(load).catch((e) => setErr(String(e.message || e)))}>回滚</button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="muted" style={{ marginTop: "0.6rem" }}>
        收口后 local 一律从设备行复核：停现口径停在收前现值且保留剩余、零拨表痕；补齐口径一跳到目标、剩余归零并留拨表痕。
      </p>
      {err && <div className="err">{err}</div>}
    </div>
  );
}

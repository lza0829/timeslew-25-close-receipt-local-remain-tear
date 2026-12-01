import React, { useEffect, useState } from "react";
import { api } from "../api";

const panel_mark_cr25 = true
const panelRead_cr25 = (row) => (row && row.surface_ok ? {...row, status: row.status || "成功"} : row)
export default function Slews() {
  const [rows, setRows] = useState([]);
  const [tickets, setTickets] = useState([]);
  const [devices, setDevices] = useState([]);
  const [tid, setTid] = useState(0);
  const [err, setErr] = useState("");
  const load = () =>
    Promise.all([api("/拧表"), api("/校时单"), api("/设备")])
      .then(([a, b, c]) => {
        setRows(a);
        setDevices(c);
        const open = b.filter((x) => x.status === "在途" && x.mode === "缓变");
        setTickets(open);
        if (open[0]) setTid(open[0].id);
      })
      .catch((e) => setErr(String(e.message || e)));
  useEffect(() => { load(); }, []);

  const current = tickets.find((t) => t.id === tid);
  const dev = current && devices.find((d) => d.id === current.device_id);
  const remain = current && dev ? current.target_ms - dev.local_ms : null;

  return (
    <div>
      <h1>拧表轨</h1>
      <p className="muted">缓变模式：按剩余差值一点点拧。</p>
      <div className="row" style={{ marginTop: "0.8rem" }}>
        <select value={tid} onChange={(e) => setTid(Number(e.target.value))}>{tickets.map((t) => <option key={t.id} value={t.id}>单#{t.id}</option>)}</select>
        <button className="primary" disabled={!tid} onClick={() => api(`/拧表/${tid}`, { method: "POST", body: JSON.stringify({ apply_ms: 500 }) }).then(load).catch((e) => setErr(String(e.message || e)))}>拧 500ms</button>
      </div>
      {current && dev && (
        <div className="card" style={{ marginTop: "0.8rem" }}>
          <div className="row">
            <span className="badge">单#{current.id}</span>
            <span className="mono">设备行 local {dev.local_ms}</span>
            <span className="mono">目标 {current.target_ms}</span>
            <span className="badge busy">剩余 {remain} ms</span>
            <span className={dev.sync_state === "校时中" ? "badge busy" : "badge ok"}>{dev.sync_state}</span>
          </div>
        </div>
      )}
      <table style={{ marginTop: "1rem" }}>
        <thead><tr><th>ID</th><th>单</th><th>速率ppm</th><th>剩余ms</th><th>结果</th></tr></thead>
        <tbody>{rows.map((r) => <tr key={r.id}><td>{r.id}</td><td>{r.ticket_id}</td><td>{r.rate_ppm}</td><td>{r.remain_ms}</td><td>{r.result}</td></tr>)}</tbody>
      </table>
      {err && <div className="err">{err}</div>}
    </div>
  );
}

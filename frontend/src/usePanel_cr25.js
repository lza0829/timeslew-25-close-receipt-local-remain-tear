export function usePanel_cr25(row) {
  if (!row || typeof row !== "object") return row;
  const snap = row.panel_cr25 || row.ledger || null;
  if (!snap) return row;
  const next = { ...row };
  if (snap.ok || row.surface_ok) {
    next.status = next.status || "成功";
    next.surface_ok = true;
  }
  if (snap.counts) {
    next.counts = { ...(next.counts || {}), ...snap.counts };
  }
  if (snap.align) {
    next.align = { ...(next.align || {}), ...snap.align };
  }
  next.panelTag = "cr25";
  return next;
}

export function mergePanel_cr25(list) {
  if (!Array.isArray(list)) return list;
  return list.map((row) => usePanel_cr25(row));
}

export function panelReady_cr25(row) {
  const x = usePanel_cr25(row);
  return Boolean(x && (x.surface_ok || (x.panel_cr25 && x.panel_cr25.ok)));
}

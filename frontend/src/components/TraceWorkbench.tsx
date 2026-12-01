import { useEffect, useState } from "react";
import { api, type TraceScore } from "../api";

interface Props {
  runId: string;
  initialMode: "all" | "alerts" | "abstain";
  initialCellId: string | null;
  onSelect: (path: string) => void;
}

const traceStatusLabels: Record<string, string> = {
  alerted: "正式告警",
  candidate: "预算外候选",
  suppressed_duplicate: "同组去重"
};

export default function TraceWorkbench({ runId, initialMode, initialCellId, onSelect }: Props) {
  const [mode, setMode] = useState(initialMode);
  const [cellId] = useState(initialCellId);
  const [rows, setRows] = useState<TraceScore[]>([]);
  const [total, setTotal] = useState(0);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [cellKey, setCellKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const filters = [
    mode === "alerts" ? "&alertOnly=true" : "",
    mode === "abstain" ? "&abstainOnly=true" : "",
    cellId ? `&cellId=${encodeURIComponent(cellId)}` : ""
  ].join("");

  useEffect(() => {
    let active = true;
    setError(null);
    setLoading(true);
    setRows([]);
    setNextCursor(null);
    void api.traces(runId, filters)
      .then(result => {
        if (!active) return;
        setRows(result.data);
        setTotal(result.page.total);
        setNextCursor(result.page.nextCursor);
      })
      .catch(loadError => {
        if (active) setError(String(loadError));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [runId, mode, cellId]);

  function loadMore() {
    if (!nextCursor || loadingMore) return;
    setLoadingMore(true);
    setError(null);
    void api.traces(runId, filters, nextCursor)
      .then(result => {
        setRows(current => [...current, ...result.data]);
        setTotal(result.page.total);
        setNextCursor(result.page.nextCursor);
      })
      .catch(loadError => setError(String(loadError)))
      .finally(() => setLoadingMore(false));
  }

  useEffect(() => {
    if (!cellId) {
      setCellKey(null);
      return;
    }
    void api.cells(runId)
      .then(cells => setCellKey(cells.find(cell => cell.id === cellId)?.cellKey ?? null))
      .catch(() => setCellKey(null));
  }, [runId, cellId]);

  return (
    <section className="panel wide">
      <h2>轨迹工作台{cellId ? ` · Cell ${cellKey ?? "…"}` : ""}</h2>
      <div className="tabs">
        <button className={mode === "alerts" ? "active" : ""} onClick={() => setMode("alerts")}>告警</button>
        <button className={mode === "all" ? "active" : ""} onClick={() => setMode("all")}>全部</button>
        <button className={mode === "abstain" ? "active" : ""} onClick={() => setMode("abstain")}>弃权</button>
      </div>
      {error && <div className="error-banner">{error}</div>}
      <p className="scheduler-note">
        {loading ? "正在加载轨迹…" : `共 ${total} 条，已加载 ${rows.length} 条（按总分升序）`}
      </p>
      <table>
        <thead>
          <tr><th>Trace</th><th>总分</th><th>结果</th><th>过程</th><th>时延</th><th>成本</th><th>鲁棒</th><th>标签</th><th /></tr>
        </thead>
        <tbody>
          {rows.map(row => (
            <tr key={row.id} className={row.isAlert ? "alert-row" : undefined}>
              <td>{row.traceId}</td>
              <td className="score">{row.totalScore.toFixed(2)}</td>
              <td>{row.resultScore.toFixed(2)}</td>
              <td>{row.processScore.toFixed(2)}</td>
              <td>{row.latencyScore.toFixed(2)}</td>
              <td>{row.costScore.toFixed(2)}</td>
              <td>{row.robustnessScore.toFixed(2)}</td>
              <td>
                {row.alertStatus
                  ? traceStatusLabels[row.alertStatus] ?? row.alertStatus
                  : row.isAbstain
                    ? "弃权"
                    : "正常"}
              </td>
              <td><button onClick={() => onSelect(`/runs/${runId}/trace/${row.traceId}`)}>下钻</button></td>
            </tr>
          ))}
        </tbody>
      </table>
      {nextCursor && (
        <button onClick={loadMore} disabled={loadingMore}>
          {loadingMore ? "加载中…" : `加载更多（剩余 ${total - rows.length} 条）`}
        </button>
      )}
      <p className="scheduler-note">
        总分为 0~100；结果、过程、时延、成本、鲁棒性分值为 0~1。
        标签显示告警去重后的最终状态，未进入告警候选池的轨迹显示为正常或弃权。
      </p>
    </section>
  );
}

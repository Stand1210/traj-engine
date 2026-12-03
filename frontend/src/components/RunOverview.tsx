import { useEffect, useState } from "react";
import { api, type CalibrationSummary, type Run, type RunStep } from "../api";

interface Props {
  runId: string;
}

export default function RunOverview({ runId }: Props) {
  const [run, setRun] = useState<Run | null>(null);
  const [steps, setSteps] = useState<RunStep[]>([]);
  const [calibration, setCalibration] = useState<CalibrationSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reviewMessage, setReviewMessage] = useState<string | null>(null);
  const [reviewBusy, setReviewBusy] = useState<"push" | "sync" | null>(null);

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const runResult = await api.run(runId);
        const stepResult = await api.runSteps(runId);
        if (!active) return;
        setRun(runResult);
        setSteps(stepResult);
        if (runResult.status === "succeeded") {
          setCalibration(await api.calibrationSummary(runId));
        }
      } catch (loadError) {
        if (active) setError(String(loadError));
      }
    }
    void load();
    const timer = window.setInterval(() => void load(), 5000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [runId]);

  async function pushReviewQueue(scope: "alerts" | "abstains" | "all") {
    setReviewBusy("push");
    setError(null);
    setReviewMessage(null);
    try {
      const result = await api.createReviewQueue(runId, { scope, limit: 50 });
      setReviewMessage(`已推送 ${result.pushed ?? 0} 条轨迹到 Langfuse 复核队列。`);
    } catch (submitError) {
      setError(String(submitError));
    } finally {
      setReviewBusy(null);
    }
  }

  async function syncReviewQueue() {
    setReviewBusy("sync");
    setError(null);
    setReviewMessage(null);
    try {
      const result = await api.syncReviewQueue(runId);
      setReviewMessage(
        `同步完成：导入 ${result.imported ?? 0} 条人工复核` +
        `${result.crossRunImported ? `（含跨 Run 复用 ${result.crossRunImported} 条）` : ""}` +
        `，${result.awaitingReview ?? 0} 条待复核。`
      );
    } catch (submitError) {
      setError(String(submitError));
    } finally {
      setReviewBusy(null);
    }
  }

  return (
    <section className="run-overview-grid">
      <div className="panel run-overview-main">
        <h2>Run 概览</h2>
        {error && <div className="error-banner">{error}</div>}
        {run?.runType === "R2" && (
          <div className="muted">
            训练 Run：仅训练样本参与评分（作为结构学习证据），不产生告警、不写回。
            本窗口的检测与告警由 R1 使用最近完成的结构按周期执行。
          </div>
        )}
        {run && (
          <div className="metric-grid">
            <div><span>状态</span><strong>{run.status}</strong></div>
            <div><span>数据集</span><strong>{run.sourceRef ?? "-"}</strong></div>
            <div><span>结构版本</span><strong>{run.structureVersion ?? "-"}</strong></div>
            <div><span>Kernel Hash</span><strong>{run.codeHash}</strong></div>
            <div>
              <span>覆盖轨迹</span>
              <strong>{run.traceCount ?? 0} 条</strong>
            </div>
            <div>
              <span>轨迹时间范围</span>
              <strong>
                {formatLocalDateTime(run.earliestTraceAt)} ~ {formatLocalDateTime(run.latestTraceAt)}
              </strong>
            </div>
            <div><span>开始</span><strong>{formatLocalDateTime(run.startedAt)}</strong></div>
            <div><span>结束</span><strong>{formatLocalDateTime(run.endedAt)}</strong></div>
          </div>
        )}
        {run?.error && <div className="error-banner">{run.error}</div>}
        {reviewMessage && <div className="success-banner">{reviewMessage}</div>}
        {reviewBusy && (
          <div className="loading-panel muted">正在与 Langfuse 交互，请稍候...</div>
        )}
        <div className="button-row review-actions">
          {run?.source === "langfuse" && run.status === "succeeded" && (
            <>
              <button
                className={reviewBusy === "push" ? "busy" : undefined}
                disabled={reviewBusy !== null}
                aria-busy={reviewBusy === "push"}
                onClick={() => void pushReviewQueue("all")}
              >
                {reviewBusy === "push" && <span className="button-spinner" aria-hidden="true" />}
                {reviewBusy === "push" ? "推送复核队列中..." : "推送告警/弃权到复核队列"}
              </button>
              <button
                className={reviewBusy === "sync" ? "busy" : undefined}
                disabled={reviewBusy !== null}
                aria-busy={reviewBusy === "sync"}
                onClick={() => void syncReviewQueue()}
              >
                {reviewBusy === "sync" && <span className="button-spinner" aria-hidden="true" />}
                {reviewBusy === "sync" ? "同步人工复核中..." : "同步 Langfuse 人工复核"}
              </button>
            </>
          )}
        </div>
      </div>
      <div className="panel run-overview-steps">
        <h2>执行步骤</h2>
        <table>
          <thead><tr><th>步骤</th><th>状态</th><th>开始</th><th>结束</th></tr></thead>
          <tbody>
            {steps.map(step => (
              <tr key={step.id}>
                <td>{step.name}</td>
                <td><span className={`status ${step.status}`}>{step.status}</span></td>
                <td>{formatLocalDateTime(step.startedAt)}</td>
                <td>{formatLocalDateTime(step.endedAt)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="panel run-overview-calibration">
        <h2>校准</h2>
        {calibration ? (
          <div className="metric-grid">
            <div>
              <span>本体累计复核（去重后）</span>
              <strong>
                {calibration.ontologyLabelCount} 条 / {calibration.ontologyReviewedTraceCount} 轨迹
              </strong>
            </div>
            <div>
              <span>当前激活版本</span>
              <strong>{calibration.activeCalibration?.id ?? "未激活"}</strong>
            </div>
            <div>
              <span>激活版本 ECE</span>
              <strong>
                {calibration.activeCalibration?.ece?.toFixed(4) ?? "-"}
              </strong>
            </div>
          </div>
        ) : <p>Run 成功后显示校准信息。</p>}
      </div>
    </section>
  );
}
import { formatLocalDateTime } from "../time";


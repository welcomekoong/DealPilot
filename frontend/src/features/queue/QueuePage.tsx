import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Badge } from "../../components/ui/Badge";
import { api, ApiError, formatKst } from "../../lib/api";

export function QueuePage() {
  const queryClient = useQueryClient();
  const [msg, setMsg] = useState<string | null>(null);
  const postsQuery = useQuery({ queryKey: ["posts"], queryFn: () => api.posts() });

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["posts"] });
    void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
  };

  const cancelMutation = useMutation({
    mutationFn: ({ id, version }: { id: string; version: number }) =>
      api.cancelPost(id, version, "operator_canceled_from_queue"),
    onSuccess: () => {
      setMsg("예약이 취소되었습니다.");
      refresh();
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : "취소 실패"),
  });

  const workerMutation = useMutation({
    mutationFn: api.runWorkerOnce,
    onSuccess: (res) => {
      setMsg(`Mock Worker 실행 완료 (처리 작업: ${res.jobs_processed}건)`);
      refresh();
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : "Worker 실행 실패"),
  });

  const reconcileMutation = useMutation({
    mutationFn: ({ id, resolution }: { id: string; resolution: "MARK_FAILED" | "MARK_PUBLISHED" }) =>
      api.reconcilePost(id, resolution, "운영자 수동 대사 확인"),
    onSuccess: () => {
      setMsg("UNKNOWN 대사가 완료되었습니다.");
      refresh();
    },
  });

  const queuePosts = (postsQuery.data?.items ?? []).filter(
    (p) => !["DRAFT", "REVIEW", "APPROVED"].includes(p.status),
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-lg font-bold text-slate-900">발행 큐 및 게시 이력</h1>
        <button
          type="button"
          disabled={workerMutation.isPending}
          onClick={() => workerMutation.mutate()}
          className="min-h-11 rounded-lg bg-slate-900 px-4 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
        >
          {workerMutation.isPending ? "실행 중..." : "Mock Worker 1회 실행"}
        </button>
      </div>

      {msg && (
        <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800">
          {msg}
        </div>
      )}

      {!queuePosts.length ? (
        <div className="rounded-xl border border-slate-200 bg-white p-5 text-xs text-slate-500">
          예약되거나 게시된 항목이 없습니다.
        </div>
      ) : (
        <div className="space-y-3">
          {queuePosts.map((p) => (
            <article key={p.id} className="rounded-xl border border-slate-200 bg-white p-4 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 className="text-sm font-bold text-slate-900">{p.product_name}</h3>
                  <p className="text-xs text-slate-500">
                    예약(KST): {formatKst(p.scheduled_at)} · 게시(KST): {formatKst(p.published_at)}
                  </p>
                </div>
                <Badge
                  variant={
                    p.status === "PUBLISHED"
                      ? "ok"
                      : p.status === "UNKNOWN" || p.status === "FAILED"
                        ? "warn"
                        : "mock"
                  }
                >
                  {p.status}
                </Badge>
              </div>
              {p.thread_id && (
                <p className="text-xs text-emerald-800">
                  Mock Thread ID: {p.thread_id} · {p.permalink}
                </p>
              )}
              {p.last_error && <p className="text-xs text-rose-700">사유: {p.last_error}</p>}

              <div className="flex flex-wrap gap-2">
                {p.status === "SCHEDULED" && (
                  <button
                    type="button"
                    disabled={cancelMutation.isPending}
                    onClick={() => cancelMutation.mutate({ id: p.id, version: p.version })}
                    className="min-h-11 rounded-lg border border-rose-300 px-3 text-xs font-semibold text-rose-700 hover:bg-rose-50"
                  >
                    예약 취소
                  </button>
                )}
                {p.status === "UNKNOWN" && (
                  <>
                    <button
                      type="button"
                      onClick={() => reconcileMutation.mutate({ id: p.id, resolution: "MARK_FAILED" })}
                      className="min-h-11 rounded-lg border border-rose-300 px-3 text-xs font-semibold text-rose-700"
                    >
                      대사: 미게시(FAILED)
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        reconcileMutation.mutate({ id: p.id, resolution: "MARK_PUBLISHED" })
                      }
                      className="min-h-11 rounded-lg bg-emerald-700 px-3 text-xs font-semibold text-white"
                    >
                      대사: 게시확인(PUBLISHED)
                    </button>
                  </>
                )}
              </div>
            </article>
          ))}
        </div>
      )}
    </div>
  );
}

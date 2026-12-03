import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge } from "../../components/ui/Badge";
import { api, formatKst } from "../../lib/api";

export function DashboardPage() {
  const queryClient = useQueryClient();
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["dashboard"],
    queryFn: api.dashboard,
    refetchInterval: 30_000,
  });

  const scanMutation = useMutation({
    mutationFn: api.scanTrends,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      void queryClient.invalidateQueries({ queryKey: ["trends"] });
      void queryClient.invalidateQueries({ queryKey: ["trend-files"] });
    },
  });

  const workerMutation = useMutation({
    mutationFn: api.runWorkerOnce,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      void queryClient.invalidateQueries({ queryKey: ["posts"] });
    },
  });

  const pauseMutation = useMutation({
    mutationFn: (paused: boolean) => api.setPause(paused, paused ? "대시보드 긴급 중지" : "운영 재개"),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      void queryClient.invalidateQueries({ queryKey: ["settings"] });
    },
  });

  if (isLoading) {
    return (
      <div className="rounded-xl border border-slate-200 bg-white p-5 text-sm text-slate-600">
        대시보드 상태를 불러오는 중입니다...
      </div>
    );
  }

  if (isError || !data) {
    return (
      <div className="rounded-xl border border-rose-200 bg-rose-50 p-5 text-sm text-rose-900">
        <p className="font-semibold">대시보드 조회 실패</p>
        <p className="mt-1 text-xs">{error instanceof Error ? error.message : "오류 발생"}</p>
        <button
          type="button"
          onClick={() => void refetch()}
          className="mt-3 min-h-11 rounded-lg bg-rose-700 px-4 text-sm font-medium text-white"
        >
          다시 시도
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-slate-900">운영 대시보드</h1>
            <p className="text-xs text-slate-500">UTC 저장 / Asia/Seoul 표시 · 실게시 기본 OFF</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={data.simulation_mode ? "mock" : "warn"}>
              {data.simulation_mode ? "시뮬레이션 (MOCK)" : "LIVE"}
            </Badge>
            <button
              type="button"
              disabled={pauseMutation.isPending}
              onClick={() => pauseMutation.mutate(!data.global_pause.paused)}
              className={`min-h-11 rounded-lg px-4 text-xs font-semibold text-white disabled:opacity-50 ${
                data.global_pause.paused
                  ? "bg-emerald-700 hover:bg-emerald-800"
                  : "bg-rose-700 hover:bg-rose-800"
              }`}
            >
              {data.global_pause.paused ? "일시정지 해제" : "긴급 발행 중지"}
            </button>
          </div>
        </div>
      </section>

      <section className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <p className="text-xs text-slate-500">후보 / 검증 완료</p>
          <p className="mt-1 text-xl font-bold">
            {data.counts.candidates_total} / {data.counts.candidates_verified}
          </p>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <p className="text-xs text-slate-500">검토 중 / 예약됨</p>
          <p className="mt-1 text-xl font-bold">
            {data.counts.posts_review} / {data.counts.posts_scheduled}
          </p>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <p className="text-xs text-slate-500">게시 완료 / UNKNOWN</p>
          <p className="mt-1 text-xl font-bold">
            {data.counts.posts_published} / {data.counts.posts_unknown}
          </p>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <p className="text-xs text-slate-500">예상 / 확정 수익</p>
          <p className="mt-1 text-xl font-bold">
            {data.revenue ? "연동됨" : "-"}
          </p>
          <p className="text-xs text-slate-400">미연동 (0원으로 추정 안 함)</p>
        </div>
      </section>

      <section className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900">인기 검색어 수신</h2>
            <Badge variant={data.trend.stale ? "warn" : "ok"}>
              {data.trend.status} {data.trend.stale ? "· STALE" : ""}
            </Badge>
          </div>
          <dl className="mt-3 space-y-1.5 text-xs text-slate-600">
            <div className="flex justify-between">
              <dt>마지막 외부 관측 (KST)</dt>
              <dd className="font-medium text-slate-900">{formatKst(data.trend.last_observed_at)}</dd>
            </div>
            <div className="flex justify-between">
              <dt>마지막 로컬 수신 (KST)</dt>
              <dd className="font-medium text-slate-900">{formatKst(data.trend.last_received_at)}</dd>
            </div>
            <div className="flex justify-between">
              <dt>다음 예상 슬롯 (KST)</dt>
              <dd className="font-medium text-slate-900">{formatKst(data.trend.next_slot_at)}</dd>
            </div>
            <div className="flex justify-between">
              <dt>검색어 연결 후보 수</dt>
              <dd className="font-medium text-slate-900">{data.trend.discovered_count}건</dd>
            </div>
          </dl>
          <button
            type="button"
            disabled={scanMutation.isPending}
            onClick={() => scanMutation.mutate()}
            className="mt-3 min-h-11 w-full rounded-lg border border-slate-300 bg-slate-50 px-3 text-xs font-semibold text-slate-800 hover:bg-slate-100 disabled:opacity-50"
          >
            {scanMutation.isPending ? "파일 확인 중..." : "지금 파일 확인 (로컬/Mock)"}
          </button>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900">단일 Worker 상태</h2>
            <Badge variant={data.worker.stale ? "warn" : "ok"}>{data.worker.status}</Badge>
          </div>
          <dl className="mt-3 space-y-1.5 text-xs text-slate-600">
            <div className="flex justify-between">
              <dt>최근 심박 (KST)</dt>
              <dd className="font-medium text-slate-900">{formatKst(data.worker.last_heartbeat_at)}</dd>
            </div>
            <div className="flex justify-between">
              <dt>LIVE_PUBLISH / TREND_IMPORT</dt>
              <dd className="font-medium text-slate-900">
                {data.safety.live_publish ? "ON" : "OFF"} /{" "}
                {data.safety.trend_import_enabled ? "ON" : "OFF"}
              </dd>
            </div>
          </dl>
          {data.simulation_mode && (
            <button
              type="button"
              disabled={workerMutation.isPending}
              onClick={() => workerMutation.mutate()}
              className="mt-3 min-h-11 w-full rounded-lg bg-slate-900 px-3 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
            >
              {workerMutation.isPending ? "실행 중..." : "Mock Worker 1회 실행 (예약 게시 처리)"}
            </button>
          )}
        </div>
      </section>
    </div>
  );
}

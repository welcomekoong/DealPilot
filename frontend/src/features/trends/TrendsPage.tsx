import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Badge } from "../../components/ui/Badge";
import { api, ApiError, formatKst } from "../../lib/api";

function buildSampleJson(): string {
  const now = new Date();
  return JSON.stringify(
    {
      schema_version: "1.0",
      source: "toss_blue_ocean",
      mode: "mock",
      status: "success",
      collected_at: now.toISOString(),
      source_updated_at: null,
      keywords: [
        { rank: 1, keyword: "온수매트" },
        { rank: 2, keyword: "가습기" },
        { rank: 3, keyword: "전기요" },
      ],
    },
    null,
    2,
  );
}

export function TrendsPage() {
  const queryClient = useQueryClient();
  const [rawJson, setRawJson] = useState("");
  const [feedback, setFeedback] = useState<string | null>(null);

  const trendsQuery = useQuery({ queryKey: ["trends"], queryFn: api.trends });
  const filesQuery = useQuery({ queryKey: ["trend-files"], queryFn: api.trendFiles });

  const importMutation = useMutation({
    mutationFn: () => api.importTrend(rawJson, "manual_ui.json"),
    onSuccess: (res) => {
      setFeedback(`수신 완료 (${res.status})`);
      void queryClient.invalidateQueries({ queryKey: ["trends"] });
      void queryClient.invalidateQueries({ queryKey: ["trend-files"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
    onError: (err) => {
      setFeedback(err instanceof ApiError ? `${err.code}: ${err.message}` : "수신 실패");
    },
  });

  const scanMutation = useMutation({
    mutationFn: api.scanTrends,
    onSuccess: (res) => {
      setFeedback(`로컬/Mock 폴더 확인 완료 (${res.processed_count}건 처리)`);
      void queryClient.invalidateQueries({ queryKey: ["trends"] });
      void queryClient.invalidateQueries({ queryKey: ["trend-files"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
  });

  const discoverMutation = useMutation({
    mutationFn: (obsId: string) => api.discoverTrend(obsId),
    onSuccess: (res) => {
      setFeedback(`후보 ${res.candidates.length}건 연결 완료`);
      void queryClient.invalidateQueries({ queryKey: ["trends"] });
      void queryClient.invalidateQueries({ queryKey: ["candidates"] });
    },
  });

  const handleImport = (e: FormEvent) => {
    e.preventDefault();
    if (!rawJson.trim()) return;
    importMutation.mutate();
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-lg font-bold text-slate-900">인기 검색어 (Mock/수동 수신)</h1>
          <p className="text-xs text-slate-500">
            최근 관측 시각: {formatKst(trendsQuery.data?.run?.observed_at_utc)}
          </p>
        </div>
        <button
          type="button"
          disabled={scanMutation.isPending}
          onClick={() => scanMutation.mutate()}
          className="min-h-11 rounded-lg bg-slate-900 px-4 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
        >
          {scanMutation.isPending ? "확인 중..." : "지금 파일 확인"}
        </button>
      </div>

      {feedback && (
        <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800">
          {feedback}
        </div>
      )}

      <section className="rounded-xl border border-slate-200 bg-white p-4">
        <h2 className="text-sm font-semibold text-slate-900">최신 슬롯 검색어</h2>
        {!trendsQuery.data?.items.length ? (
          <p className="mt-2 text-xs text-slate-500">
            수신된 검색어가 없습니다. 아래 수동 JSON 입력 또는 &apos;지금 파일 확인&apos;을 실행하세요.
          </p>
        ) : (
          <div className="mt-3 space-y-2">
            {trendsQuery.data.items.map((item) => (
              <div
                key={item.observation_id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 p-3"
              >
                <div className="flex items-center gap-2">
                  <span className="inline-flex h-7 w-7 items-center justify-center rounded-full bg-slate-900 text-xs font-bold text-white">
                    {item.rank ?? "-"}
                  </span>
                  <div>
                    <p className="text-sm font-semibold text-slate-900">{item.keyword}</p>
                    <p className="text-xs text-slate-500">
                      변동:{" "}
                      {item.rank_delta !== null
                        ? `${item.rank_delta > 0 ? "+" : ""}${item.rank_delta} (${item.movement})`
                        : item.movement}{" "}
                      · 연결 후보 {item.candidate_count}건
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  disabled={discoverMutation.isPending}
                  onClick={() => discoverMutation.mutate(item.observation_id)}
                  className="min-h-11 rounded-lg border border-slate-300 px-3 text-xs font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50"
                >
                  Mock 후보 발굴
                </button>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="rounded-xl border border-slate-200 bg-white p-4">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold text-slate-900">수동 JSON 입력 (schema v1.0)</h2>
          <button
            type="button"
            onClick={() => setRawJson(buildSampleJson())}
            className="text-xs font-medium text-slate-600 underline"
          >
            Mock 샘플 채우기
          </button>
        </div>
        <form onSubmit={handleImport} className="mt-2 space-y-2">
          <textarea
            rows={6}
            value={rawJson}
            onChange={(e) => setRawJson(e.target.value)}
            placeholder='{"schema_version":"1.0","source":"toss_blue_ocean","mode":"mock",...}'
            className="w-full rounded-lg border border-slate-300 p-2.5 font-mono text-xs focus:border-slate-900 focus:outline-none"
          />
          <button
            type="submit"
            disabled={importMutation.isPending}
            className="min-h-11 rounded-lg bg-slate-900 px-4 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
          >
            {importMutation.isPending ? "검증 및 수신 중..." : "수동 JSON 수신"}
          </button>
        </form>
      </section>

      <section className="rounded-xl border border-slate-200 bg-white p-4">
        <h2 className="text-sm font-semibold text-slate-900">파일 수신 이력</h2>
        <div className="mt-2 space-y-2">
          {(filesQuery.data?.items ?? []).map((f) => (
            <div
              key={f.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-xs"
            >
              <div>
                <p className="font-medium text-slate-900">{f.basename}</p>
                <p className="text-slate-500">
                  수신: {formatKst(f.received_at_utc)}
                  {f.sanitized_error ? ` · ${f.sanitized_error}` : ""}
                </p>
              </div>
              <Badge variant={f.status === "IMPORTED" ? "ok" : f.status === "DUPLICATE" ? "neutral" : "warn"}>
                {f.status}
              </Badge>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}

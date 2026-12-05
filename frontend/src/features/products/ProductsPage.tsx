import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Badge } from "../../components/ui/Badge";
import {
  api,
  ApiError,
  formatKst,
  type CandidateItem,
  type CuratedCandidateItem,
  type PriceCheckResponse,
} from "../../lib/api";

function computeUnitPriceLabel(title: string, priceKrw: number | null): string | null {
  if (!priceKrw || priceKrw <= 0) return null;
  const parts: string[] = [];
  const qtyMatch = title.match(/(\d+)\s*(?:개|입|팩|병|통|봉|박스|매|EA|ea)/);
  const qty = qtyMatch ? Number(qtyMatch[1]) : 1;
  if (qty > 1) {
    parts.push(`개당 ${Math.round(priceKrw / qty).toLocaleString()}원`);
  }
  const weightMatch = title.match(/(\d+(?:\.\d+)?)\s*(kg|g|ml|L|l)\b/i);
  if (weightMatch) {
    const rawVal = Number(weightMatch[1]);
    const unit = weightMatch[2].toLowerCase();
    const totalBase =
      unit === "kg" || unit === "l" ? rawVal * 1000 * qty : rawVal * qty;
    if (totalBase > 0) {
      const per100 = Math.round((priceKrw / totalBase) * 100);
      const baseLabel = unit === "kg" || unit === "g" ? "100g" : "100ml";
      parts.push(`${baseLabel}당 ${per100.toLocaleString()}원`);
    }
  }
  return parts.length > 0 ? parts.join(" · ") : null;
}

function VerifyInlineForm({ candidate }: { candidate: CandidateItem }) {
  const queryClient = useQueryClient();
  const [itemId, setItemId] = useState(candidate.taca_item_id || "");
  const [price, setPrice] = useState(candidate.price_krw ? String(candidate.price_krw) : "");
  const [err, setErr] = useState<string | null>(null);

  const mutation = useMutation({
    mutationFn: () =>
      api.verifyCandidate(candidate.id, {
        verified_item_id: itemId.trim(),
        price_krw: Number(price),
        original_price_krw: candidate.original_price_krw,
        sold_out: false,
        conditions: candidate.conditions,
      }),
    onSuccess: () => {
      setErr(null);
      void queryClient.invalidateQueries({ queryKey: ["candidates"] });
      void queryClient.invalidateQueries({ queryKey: ["products"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
    onError: (e) => {
      setErr(e instanceof ApiError ? e.message : "검증 실패");
    },
  });

  if (candidate.status === "VERIFIED") {
    return (
      <div className="mt-3 border-t border-slate-100 pt-2.5">
        <Badge variant="ok">검토함 이동 완료 ({candidate.taca_item_id})</Badge>
      </div>
    );
  }

  return (
    <div className="mt-3 space-y-2 border-t border-slate-100 pt-3">
      <div className="grid grid-cols-1 gap-2">
        <input
          type="text"
          placeholder="옵션 상품 ID (taca_item_id)"
          value={itemId}
          onChange={(e) => setItemId(e.target.value)}
          className="min-h-10 rounded-lg border border-slate-300 px-2.5 text-xs"
        />
        <input
          type="number"
          placeholder="확인 가격 (원)"
          value={price}
          onChange={(e) => setPrice(e.target.value)}
          className="min-h-10 rounded-lg border border-slate-300 px-2.5 text-xs"
        />
        <button
          type="button"
          disabled={mutation.isPending || !itemId.trim() || !price}
          onClick={() => mutation.mutate()}
          className="min-h-11 rounded-lg bg-emerald-700 px-3 text-xs font-semibold text-white hover:bg-emerald-800 disabled:opacity-50"
        >
          {mutation.isPending ? "처리 중..." : "검토함 이동"}
        </button>
      </div>
      {err && <p className="text-xs text-rose-700">{err}</p>}
    </div>
  );
}

type CandidateViewTab = "all" | "top10" | "daily5" | "trends" | "hot_sections";

export function ProductsPage() {
  const queryClient = useQueryClient();
  const [activeTab, setActiveTab] = useState<CandidateViewTab>("all");
  const [showManual, setShowManual] = useState(false);
  const [showLogs, setShowLogs] = useState(false);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [sectionFilter, setSectionFilter] = useState("ALL");
  const [priceChecks, setPriceChecks] = useState<Record<string, PriceCheckResponse>>({});
  const [title, setTitle] = useState("");
  const [price, setPrice] = useState("");
  const [origPrice, setOrigPrice] = useState("");
  const [itemId, setItemId] = useState("");
  const [url, setUrl] = useState("");
  const [conditions, setConditions] = useState("");
  const [msg, setMsg] = useState<string | null>(null);

  const candidatesQuery = useQuery({
    queryKey: ["candidates"],
    queryFn: () => api.candidates(),
  });
  const recQuery = useQuery({
    queryKey: ["candidate-recommendations"],
    queryFn: api.candidateRecommendations,
  });
  const driveQuery = useQuery({ queryKey: ["drive-config"], queryFn: api.driveConfig });
  const logsQuery = useQuery({
    queryKey: ["drive-logs"],
    queryFn: () => api.driveLogs(50),
  });

  const priceCheckMutation = useMutation({
    mutationFn: (candidateId: string) => api.priceCheckCandidate(candidateId),
    onSuccess: (res, candidateId) => {
      setPriceChecks((prev) => ({ ...prev, [candidateId]: res }));
    },
  });

  const allCandidates: CuratedCandidateItem[] = candidatesQuery.data?.items ?? [];
  const sectionNames = Array.from(
    new Set(
      allCandidates
        .map((c) => {
          const m = c.source_ref.match(/^section:([^|]+)\|/);
          return m ? m[1] : null;
        })
        .filter((s): s is string => Boolean(s)),
    ),
  ).sort();
  const tabSource: CuratedCandidateItem[] =
    activeTab === "top10"
      ? (recQuery.data?.top10 ?? [])
      : activeTab === "daily5"
        ? (recQuery.data?.daily5 ?? [])
        : activeTab === "trends"
          ? (recQuery.data?.trend_matched ?? [])
          : activeTab === "hot_sections"
            ? (recQuery.data?.hot_sections ?? [])
            : allCandidates;
  const candidates =
    sectionFilter === "ALL"
      ? tabSource
      : tabSource.filter((c) => c.source_ref.startsWith(`section:${sectionFilter}|`));
  const pendingCandidates = candidates.filter((c) => c.status !== "VERIFIED");
  const allPendingSelected =
    pendingCandidates.length > 0 && pendingCandidates.every((c) => selectedIds.includes(c.id));

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    );
  };

  const toggleSelectAll = () => {
    if (allPendingSelected) {
      setSelectedIds([]);
    } else {
      setSelectedIds(pendingCandidates.map((c) => c.id));
    }
  };

  const bulkVerifyMutation = useMutation({
    mutationFn: (payload: { candidate_ids?: string[]; all_pending?: boolean }) =>
      api.bulkVerifyCandidates(payload),
    onSuccess: (res) => {
      setSelectedIds([]);
      const skipNote =
        res.skipped_count > 0
          ? ` (제외 ${res.skipped_count}건: 옵션 ID 또는 가격 확인 필요)`
          : "";
      setMsg(`검토함 이동 완료: ${res.moved_count}건${skipNote}`);
      void queryClient.invalidateQueries({ queryKey: ["candidates"] });
      void queryClient.invalidateQueries({ queryKey: ["products"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : "일괄 이동 실패"),
  });

  const syncMutation = useMutation({
    mutationFn: (useMock: boolean) => api.syncDrivePdfs(useMock),
    onSuccess: (res) => {
      setMsg(`Drive PDF 동기화 완료: 신규 후보 ${res.total_created}건`);
      void queryClient.invalidateQueries({ queryKey: ["candidates"] });
      void queryClient.invalidateQueries({ queryKey: ["candidate-recommendations"] });
      void queryClient.invalidateQueries({ queryKey: ["drive-logs"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : "PDF 동기화 실패"),
  });

  const createMutation = useMutation({
    mutationFn: () =>
      api.createCandidate({
        title: title.trim(),
        price_krw: price ? Number(price) : null,
        original_price_krw: origPrice ? Number(origPrice) : null,
        taca_item_id: itemId.trim() || null,
        url: url.trim() || null,
        conditions: conditions.trim() || null,
      }),
    onSuccess: () => {
      setTitle("");
      setPrice("");
      setOrigPrice("");
      setItemId("");
      setUrl("");
      setConditions("");
      setShowManual(false);
      setMsg("후보 상품이 등록되었습니다.");
      void queryClient.invalidateQueries({ queryKey: ["candidates"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
    onError: (e) => {
      setMsg(e instanceof ApiError ? e.message : "등록 실패");
    },
  });

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return;
    createMutation.mutate();
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-lg font-bold text-slate-900">후보 상품 목록 (Google Drive PDF)</h1>
          <p className="text-xs text-slate-500">
            연결 계정: {driveQuery.data?.active_account || "미연결 (설정 탭에서 연결)"}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            disabled={syncMutation.isPending || !driveQuery.data?.active_account}
            onClick={() => syncMutation.mutate(false)}
            className="min-h-11 rounded-lg bg-emerald-700 px-3 text-xs font-semibold text-white hover:bg-emerald-800 disabled:opacity-50"
          >
            {syncMutation.isPending ? "불러오는 중..." : "Drive PDF 불러오기"}
          </button>
          <button
            type="button"
            disabled={syncMutation.isPending}
            onClick={() => syncMutation.mutate(true)}
            className="min-h-11 rounded-lg border border-slate-300 bg-white px-3 text-xs font-semibold text-slate-800 hover:bg-slate-50"
          >
            샘플 PDF 테스트
          </button>
          <button
            type="button"
            onClick={() => setShowLogs((v) => !v)}
            className="min-h-11 rounded-lg border border-slate-300 bg-white px-3 text-xs font-semibold text-slate-800 hover:bg-slate-50"
          >
            {showLogs
              ? "추출 로그 닫기"
              : `PDF 추출 로그 (${logsQuery.data?.items.length ?? 0})`}
          </button>
          <button
            type="button"
            onClick={() => setShowManual((v) => !v)}
            className="min-h-11 rounded-lg border border-slate-300 bg-white px-3 text-xs font-semibold text-slate-800 hover:bg-slate-50"
          >
            {showManual ? "수동 등록 닫기" : "+ 수동 등록"}
          </button>
        </div>
      </div>

      {showLogs && (
        <section className="rounded-xl border border-slate-200 bg-white p-4 space-y-2">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-900">
              PDF 상품 추출 로그 (날짜 · 폴더 · 추출/신규 건수)
            </h2>
            <button
              type="button"
              onClick={() => void logsQuery.refetch()}
              className="text-xs font-medium text-slate-600 underline"
            >
              새로고침
            </button>
          </div>
          {!(logsQuery.data?.items.length ?? 0) ? (
            <p className="text-xs text-slate-500">아직 기록된 PDF 추출 로그가 없습니다.</p>
          ) : (
            <div className="max-h-72 space-y-1.5 overflow-y-auto">
              {(logsQuery.data?.items ?? []).map((log) => (
                <div
                  key={log.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-xs"
                >
                  <div>
                    <p className="font-semibold text-slate-900">
                      {formatKst(log.synced_at)} · {log.path}
                      {log.date_folder && log.file_name
                        ? ` (${log.date_folder}/${log.file_name})`
                        : ""}
                    </p>
                    <p className="text-slate-600">
                      {log.status === "OK"
                        ? `추출 ${log.parsed_count}건 / 신규 등록 ${log.created_count}건`
                        : `오류: ${log.error || log.status}`}
                      {log.mock ? " · MOCK" : ""}
                    </p>
                  </div>
                  <Badge variant={log.status === "OK" ? "ok" : "warn"}>{log.status}</Badge>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {msg && (
        <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800">
          {msg}
        </div>
      )}

      {showManual && (
        <section className="rounded-xl border border-slate-200 bg-white p-4">
          <h2 className="text-sm font-semibold text-slate-900">상품 수동 등록 (보조)</h2>
          <form onSubmit={handleSubmit} className="mt-3 grid grid-cols-1 gap-2.5 sm:grid-cols-2">
            <input
              type="text"
              required
              placeholder="상품명 (필수)"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              className="min-h-11 rounded-lg border border-slate-300 px-3 text-sm sm:col-span-2"
            />
            <input
              type="number"
              placeholder="표시가 (원)"
              value={price}
              onChange={(e) => setPrice(e.target.value)}
              className="min-h-11 rounded-lg border border-slate-300 px-3 text-sm"
            />
            <input
              type="number"
              placeholder="원가 (선택, 원)"
              value={origPrice}
              onChange={(e) => setOrigPrice(e.target.value)}
              className="min-h-11 rounded-lg border border-slate-300 px-3 text-sm"
            />
            <input
              type="text"
              placeholder="옵션 상품 ID (taca_item_id, 선택)"
              value={itemId}
              onChange={(e) => setItemId(e.target.value)}
              className="min-h-11 rounded-lg border border-slate-300 px-3 text-sm"
            />
            <input
              type="text"
              placeholder="조건 (예: 무료배송)"
              value={conditions}
              onChange={(e) => setConditions(e.target.value)}
              className="min-h-11 rounded-lg border border-slate-300 px-3 text-sm"
            />
            <input
              type="url"
              placeholder="상품 URL (선택)"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              className="min-h-11 rounded-lg border border-slate-300 px-3 text-sm sm:col-span-2"
            />
            <button
              type="submit"
              disabled={createMutation.isPending}
              className="min-h-11 rounded-lg bg-slate-900 px-4 text-sm font-semibold text-white hover:bg-slate-800 disabled:opacity-50 sm:col-span-2"
            >
              {createMutation.isPending ? "등록 중..." : "후보 등록"}
            </button>
          </form>
        </section>
      )}

      <section className="flex flex-wrap gap-2">
        {(
          [
            { id: "all", label: `전체 (${allCandidates.length})` },
            { id: "top10", label: `1. 추천 Top 10 (${recQuery.data?.top10.length ?? 0})` },
            { id: "daily5", label: `2. 오늘의 5개 (${recQuery.data?.daily5.length ?? 0})` },
            {
              id: "trends",
              label: `3. 토스 검색어 관련 (${recQuery.data?.trend_matched.length ?? 0})`,
            },
            {
              id: "hot_sections",
              label: `4. 인기 섹션 예상 (${recQuery.data?.hot_sections.length ?? 0})`,
            },
          ] as const
        ).map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => {
              setActiveTab(tab.id);
              setSelectedIds([]);
            }}
            className={`min-h-10 rounded-lg px-3 text-xs font-semibold transition ${
              activeTab === tab.id
                ? "bg-slate-900 text-white"
                : "border border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </section>

      {activeTab === "trends" && (recQuery.data?.latest_trend_keywords.length ?? 0) > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-xs">
          <span className="font-semibold text-slate-700">최신 토스 검색어:</span>
          {recQuery.data!.latest_trend_keywords.map((t) => (
            <Badge key={t.keyword} variant="mock">
              {t.rank ? `#${t.rank} ` : ""}
              {t.keyword}
            </Badge>
          ))}
        </div>
      )}

      {activeTab === "hot_sections" && (recQuery.data?.hot_section_summary.length ?? 0) > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-xs">
          <span className="font-semibold text-slate-700">예상 인기 섹션:</span>
          {recQuery.data!.hot_section_summary.map((s) => (
            <Badge key={s.section} variant="ok">
              {s.section} ({s.count})
            </Badge>
          ))}
        </div>
      )}

      <section className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white px-4 py-3">
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex min-h-10 cursor-pointer items-center gap-2 text-xs font-semibold text-slate-800">
            <input
              type="checkbox"
              checked={allPendingSelected}
              disabled={pendingCandidates.length === 0}
              onChange={toggleSelectAll}
              className="h-4 w-4"
            />
            미검증 전체 선택 ({selectedIds.length} / {pendingCandidates.length})
          </label>
          {sectionNames.length > 0 && (
            <select
              aria-label="섹션 필터"
              value={sectionFilter}
              onChange={(e) => {
                setSectionFilter(e.target.value);
                setSelectedIds([]);
              }}
              className="min-h-10 rounded-lg border border-slate-300 bg-white px-2.5 text-xs font-medium text-slate-800"
            >
              <option value="ALL">전체 섹션 ({allCandidates.length}건)</option>
              {sectionNames.map((sec) => (
                <option key={sec} value={sec}>
                  {sec}
                </option>
              ))}
            </select>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            disabled={bulkVerifyMutation.isPending || selectedIds.length === 0}
            onClick={() => bulkVerifyMutation.mutate({ candidate_ids: selectedIds })}
            className="min-h-11 rounded-lg bg-slate-900 px-3.5 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-40"
          >
            선택 항목 검토함 이동 ({selectedIds.length}건)
          </button>
          <button
            type="button"
            disabled={bulkVerifyMutation.isPending || pendingCandidates.length === 0}
            onClick={() => bulkVerifyMutation.mutate({ all_pending: true })}
            className="min-h-11 rounded-lg bg-emerald-700 px-3.5 text-xs font-semibold text-white hover:bg-emerald-800 disabled:opacity-40"
          >
            전체 검토함 이동 ({pendingCandidates.length}건)
          </button>
        </div>
      </section>

      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-slate-900">수집된 후보 ({candidates.length}건)</h2>
        {!candidates.length ? (
          <div className="rounded-xl border border-slate-200 bg-white p-5 text-xs text-slate-500">
            아직 수집된 후보가 없습니다. 상단의 &apos;Drive PDF 불러오기&apos; 또는 &apos;샘플 PDF 테스트&apos;를 실행하세요.
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {candidates.map((cand) => {
              const isVerified = cand.status === "VERIFIED";
              const isChecked = selectedIds.includes(cand.id);
              const unitLabel = computeUnitPriceLabel(cand.title, cand.price_krw);
              const q = encodeURIComponent(cand.title);
              return (
                <article
                  key={cand.id}
                  className={`flex flex-col justify-between rounded-xl border bg-white p-4 shadow-xs transition ${
                    isChecked ? "border-slate-900 ring-1 ring-slate-900" : "border-slate-200"
                  }`}
                >
                  <div className="space-y-2">
                    <div className="flex items-start justify-between gap-2">
                      <label className="flex cursor-pointer items-start gap-2">
                        {!isVerified && (
                          <input
                            type="checkbox"
                            checked={isChecked}
                            onChange={() => toggleSelect(cand.id)}
                            className="mt-0.5 h-4 w-4 shrink-0"
                            aria-label={`${cand.title} 선택`}
                          />
                        )}
                        <h3 className="line-clamp-2 text-sm font-bold text-slate-900">
                          {cand.title}
                        </h3>
                      </label>
                      <Badge variant={isVerified ? "ok" : "mock"}>{cand.status}</Badge>
                    </div>

                    <div className="space-y-1">
                      <p className="text-base font-bold text-slate-900">
                        {cand.price_krw ? `${cand.price_krw.toLocaleString()}원` : "가격 미확인"}
                        {cand.original_price_krw && (
                          <span className="ml-1.5 text-xs font-normal text-slate-400 line-through">
                            {cand.original_price_krw.toLocaleString()}원
                          </span>
                        )}
                      </p>
                      {unitLabel && (
                        <p className="text-xs font-medium text-emerald-800">{unitLabel}</p>
                      )}
                      {(cand.suggested_slot_kst || (cand.reasons && cand.reasons.length > 0)) && (
                        <div className="flex flex-wrap gap-1 pt-0.5">
                          {cand.suggested_slot_kst && (
                            <Badge variant="ok">추천 {cand.suggested_slot_kst}</Badge>
                          )}
                          {(cand.reasons ?? []).map((r) => (
                            <Badge key={r} variant="neutral">
                              {r}
                            </Badge>
                          ))}
                        </div>
                      )}
                      <p className="text-xs text-slate-500">
                        점수 {cand.curated_score ?? cand.score}점 · {formatKst(cand.seen_at)}
                      </p>
                      <p className="truncate text-[11px] text-slate-400" title={cand.source_ref}>
                        {cand.source_ref}
                      </p>
                    </div>

                    <div className="flex flex-wrap gap-1.5 pt-1">
                      <button
                        type="button"
                        disabled={priceCheckMutation.isPending}
                        onClick={() => priceCheckMutation.mutate(cand.id)}
                        className="rounded-md border border-emerald-300 bg-emerald-50 px-2 py-1 text-[11px] font-semibold text-emerald-900 hover:bg-emerald-100 disabled:opacity-50"
                      >
                        시세 비교(API)
                      </button>
                      <a
                        href={`https://search.shopping.naver.com/search/all?query=${q}`}
                        target="_blank"
                        rel="noreferrer"
                        className="rounded-md border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                      >
                        네이버 ↗
                      </a>
                      <a
                        href={`https://www.coupang.com/np/search?q=${q}`}
                        target="_blank"
                        rel="noreferrer"
                        className="rounded-md border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                      >
                        쿠팡 ↗
                      </a>
                      {cand.normalized_url && (
                        <a
                          href={cand.normalized_url}
                          target="_blank"
                          rel="noreferrer"
                          className="rounded-md border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                        >
                          원본 ↗
                        </a>
                      )}
                    </div>
                    {priceChecks[cand.id] && (
                      <div className="rounded-lg bg-slate-50 p-2 text-[11px] text-slate-700">
                        {priceChecks[cand.id].status === "OK" ? (
                          <p className="font-semibold text-emerald-900">
                            네이버 시세({priceChecks[cand.id].basis}):{" "}
                            {priceChecks[cand.id].market_median_unit_krw?.toLocaleString() ?? "-"}원
                            {priceChecks[cand.id].diff_pct !== null &&
                            priceChecks[cand.id].diff_pct !== undefined
                              ? ` (토스 ${priceChecks[cand.id].diff_pct! > 0 ? "+" : ""}${priceChecks[cand.id].diff_pct}%)`
                              : ""}
                          </p>
                        ) : (
                          <p className="text-amber-800">{priceChecks[cand.id].detail}</p>
                        )}
                      </div>
                    )}
                  </div>

                  <VerifyInlineForm candidate={cand} />
                </article>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Badge } from "../../components/ui/Badge";
import { api, ApiError, type PostItem } from "../../lib/api";

function PostReviewCard({ post }: { post: PostItem }) {
  const queryClient = useQueryClient();
  const [text, setText] = useState(post.draft_text || "");
  const [ack, setAck] = useState(true);
  const [scheduleInput, setScheduleInput] = useState(() => {
    const d = new Date(Date.now() + 60_000);
    return new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
  });
  const [msg, setMsg] = useState<string | null>(null);

  const refreshAll = () => {
    void queryClient.invalidateQueries({ queryKey: ["posts"] });
    void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
  };

  const updateMutation = useMutation({
    mutationFn: () => api.updatePost(post.id, post.version, text),
    onSuccess: () => {
      setMsg("초안이 저장되었습니다. (승인 후 수정 시 재승인 필요)");
      refreshAll();
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : "저장 실패"),
  });

  const approveMutation = useMutation({
    mutationFn: () => api.approvePost(post.id, post.version, ack),
    onSuccess: () => {
      setMsg("승인되었습니다. 예약 시각을 선택해 예약하세요.");
      refreshAll();
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : "승인 실패"),
  });

  const scheduleMutation = useMutation({
    mutationFn: () =>
      api.schedulePost(post.id, post.version, new Date(scheduleInput).toISOString()),
    onSuccess: () => {
      setMsg("발행 큐에 예약되었습니다.");
      refreshAll();
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : "예약 실패"),
  });

  const charCount = text.trim().length;
  const hasDisclosure = text.trim().startsWith("[광고]");

  return (
    <article className="rounded-xl border border-slate-200 bg-white p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-bold text-slate-900">{post.product_name}</h3>
          <p className="text-xs text-slate-500">
            링크: {post.short_url} · v{post.version}
          </p>
        </div>
        <Badge variant={post.status === "APPROVED" ? "ok" : "mock"}>{post.status}</Badge>
      </div>

      <textarea
        rows={6}
        value={text}
        onChange={(e) => setText(e.target.value)}
        className="w-full rounded-lg border border-slate-300 p-2.5 text-xs focus:border-slate-900 focus:outline-none"
      />
      <div className="flex flex-wrap items-center justify-between text-xs text-slate-500">
        <span>광고 표시: {hasDisclosure ? "확인됨" : "필수 누락"}</span>
        <span className={charCount > 450 ? "font-bold text-rose-700" : ""}>{charCount} / 450자</span>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={updateMutation.isPending}
          onClick={() => updateMutation.mutate()}
          className="min-h-11 rounded-lg border border-slate-300 px-3 text-xs font-semibold text-slate-800 hover:bg-slate-50 disabled:opacity-50"
        >
          초안 저장
        </button>

        {post.status === "REVIEW" && (
          <>
            <label className="flex items-center gap-1.5 text-xs text-slate-700">
              <input
                type="checkbox"
                checked={ack}
                onChange={(e) => setAck(e.target.checked)}
                className="h-4 w-4"
              />
              광고 표시·가격 확인 동의
            </label>
            <button
              type="button"
              disabled={approveMutation.isPending || !ack}
              onClick={() => approveMutation.mutate()}
              className="min-h-11 rounded-lg bg-emerald-700 px-4 text-xs font-semibold text-white hover:bg-emerald-800 disabled:opacity-50"
            >
              승인
            </button>
          </>
        )}

        {post.status === "APPROVED" && (
          <div className="flex flex-wrap items-center gap-2">
            <input
              type="datetime-local"
              value={scheduleInput}
              onChange={(e) => setScheduleInput(e.target.value)}
              className="min-h-11 rounded-lg border border-slate-300 px-2.5 text-xs"
            />
            <button
              type="button"
              disabled={scheduleMutation.isPending}
              onClick={() => scheduleMutation.mutate()}
              className="min-h-11 rounded-lg bg-slate-900 px-4 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
            >
              예약 등록
            </button>
          </div>
        )}
      </div>
      {msg && <p className="text-xs text-slate-700">{msg}</p>}
    </article>
  );
}

export function ReviewPage() {
  const queryClient = useQueryClient();
  const [msg, setMsg] = useState<string | null>(null);
  const productsQuery = useQuery({ queryKey: ["products"], queryFn: api.products });
  const postsQuery = useQuery({ queryKey: ["posts"], queryFn: () => api.posts() });
  const settingsQuery = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const isTossLive = Boolean(
    settingsQuery.data?.safety.provider_mode === "live" &&
      settingsQuery.data?.safety.toss_live_enabled,
  );

  const issueLinkMutation = useMutation({
    mutationFn: (productId: string) => api.issueLink(productId),
    onSuccess: () => {
      setMsg(
        isTossLive
          ? "토스 공식 쉐어링크가 발급되었습니다."
          : "Mock 쉐어링크가 발급되었습니다.",
      );
      void queryClient.invalidateQueries({ queryKey: ["products"] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : "링크 발급 실패"),
  });

  const [manualProductId, setManualProductId] = useState<string | null>(null);
  const [manualUrl, setManualUrl] = useState("");
  const [manualEvidence, setManualEvidence] = useState("");

  const manualLinkMutation = useMutation({
    mutationFn: () =>
      api.registerManualLink(manualProductId!, {
        short_url: manualUrl.trim(),
        evidence: manualEvidence.trim(),
      }),
    onSuccess: () => {
      setMsg("본인 크리에이터 어드민 쉐어링크가 등록되었습니다.");
      setManualProductId(null);
      setManualUrl("");
      setManualEvidence("");
      void queryClient.invalidateQueries({ queryKey: ["products"] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : "수동 링크 등록 실패"),
  });

  const createPostMutation = useMutation({
    mutationFn: ({ productId, linkId }: { productId: string; linkId: string }) =>
      api.createPost(productId, linkId),
    onSuccess: () => {
      setMsg("검토 초안이 생성되었습니다.");
      void queryClient.invalidateQueries({ queryKey: ["posts"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : "초안 생성 실패"),
  });

  const reviewPosts = (postsQuery.data?.items ?? []).filter((p) =>
    ["DRAFT", "REVIEW", "APPROVED"].includes(p.status),
  );

  return (
    <div className="space-y-4">
      <h1 className="text-lg font-bold text-slate-900">검토함 · Mock 쉐어링크 및 초안 승인</h1>
      {msg && (
        <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800">
          {msg}
        </div>
      )}

      <section className="rounded-xl border border-slate-200 bg-white p-4">
        <h2 className="text-sm font-semibold text-slate-900">검증 완료 상품</h2>
        {!productsQuery.data?.items.length ? (
          <p className="mt-2 text-xs text-slate-500">
            검증 완료된 상품이 없습니다. &apos;후보&apos; 탭에서 상품을 등록·검증하세요.
          </p>
        ) : (
          <div className="mt-3 space-y-2">
            {productsQuery.data.items.map((p) => (
              <div
                key={p.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 p-3"
              >
                <div>
                  <p className="text-sm font-semibold text-slate-900">{p.name}</p>
                  <p className="text-xs text-slate-500">
                    ID: {p.taca_item_id} · {p.price_krw?.toLocaleString() ?? "-"}원
                    {p.links[0] ? ` · ${p.links[0].short_url}` : ""}
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  {!p.links.length ? (
                    <>
                      <button
                        type="button"
                        disabled={issueLinkMutation.isPending}
                        onClick={() => issueLinkMutation.mutate(p.id)}
                        className="min-h-11 rounded-lg bg-slate-900 px-3 text-xs font-semibold text-white hover:bg-slate-800"
                      >
                        {isTossLive ? "토스 쉐어링크 발급 (LIVE)" : "Mock 쉐어링크 발급"}
                      </button>
                      <button
                        type="button"
                        onClick={() => setManualProductId(manualProductId === p.id ? null : p.id)}
                        className="min-h-11 rounded-lg border border-slate-300 px-3 text-xs font-semibold text-slate-800 hover:bg-slate-50"
                      >
                        본인 링크 수동 등록
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      disabled={createPostMutation.isPending}
                      onClick={() =>
                        createPostMutation.mutate({ productId: p.id, linkId: p.links[0].id })
                      }
                      className="min-h-11 rounded-lg bg-emerald-700 px-3 text-xs font-semibold text-white hover:bg-emerald-800"
                    >
                      초안 생성 ({p.links[0].origin_type})
                    </button>
                  )}
                </div>
                {manualProductId === p.id && (
                  <div className="mt-2 w-full space-y-2 border-t border-slate-100 pt-2">
                    <input
                      type="url"
                      placeholder="https://sharelink.toss.im/s/... (본인 크리에이터 어드민 발급 링크)"
                      value={manualUrl}
                      onChange={(e) => setManualUrl(e.target.value)}
                      className="min-h-11 w-full rounded-lg border border-slate-300 px-3 text-xs"
                    />
                    <input
                      type="text"
                      placeholder="발급 확인 근거 (예: 본인 어드민 직접 발급 확인)"
                      value={manualEvidence}
                      onChange={(e) => setManualEvidence(e.target.value)}
                      className="min-h-11 w-full rounded-lg border border-slate-300 px-3 text-xs"
                    />
                    <button
                      type="button"
                      disabled={manualLinkMutation.isPending || !manualUrl.trim() || !manualEvidence.trim()}
                      onClick={() => manualLinkMutation.mutate()}
                      className="min-h-11 rounded-lg bg-slate-900 px-4 text-xs font-semibold text-white disabled:opacity-50"
                    >
                      수동 링크 저장
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-slate-900">검토 및 승인 대기 ({reviewPosts.length}건)</h2>
        {reviewPosts.map((post) => (
          <PostReviewCard key={`${post.id}-${post.version}`} post={post} />
        ))}
      </section>
    </div>
  );
}

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Badge } from "../../components/ui/Badge";
import { api, ApiError, type DrivePdfSource } from "../../lib/api";

export function SettingsPage() {
  const queryClient = useQueryClient();
  const settingsQuery = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const driveQuery = useQuery({ queryKey: ["drive-config"], queryFn: api.driveConfig });

  const [newLabel, setNewLabel] = useState("");
  const [newPath, setNewPath] = useState("");
  const [driveMsg, setDriveMsg] = useState<string | null>(null);

  const pauseMutation = useMutation({
    mutationFn: (pause: boolean) => api.setPause(pause, pause ? "설정에서 일시정지" : "운영 재개"),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["settings"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
  });

  const tossCheckMutation = useMutation({
    mutationFn: () => api.checkConnection("toss"),
  });

  const threadsCheckMutation = useMutation({
    mutationFn: () => api.checkConnection("threads"),
  });

  const driveOAuthMutation = useMutation({
    mutationFn: api.startDriveOAuth,
    onSuccess: (res) => {
      window.location.href = res.authorize_url;
    },
    onError: (e) => setDriveMsg(e instanceof ApiError ? e.message : "OAuth 시작 실패"),
  });

  const driveUpdateMutation = useMutation({
    mutationFn: (payload: { active_account?: string; sources?: DrivePdfSource[] }) =>
      api.updateDriveConfig(payload),
    onSuccess: () => {
      setDriveMsg("Google Drive 설정이 저장되었습니다.");
      void queryClient.invalidateQueries({ queryKey: ["drive-config"] });
    },
    onError: (e) => setDriveMsg(e instanceof ApiError ? e.message : "설정 저장 실패"),
  });

  const driveDeleteAccountMutation = useMutation({
    mutationFn: (email: string) => api.deleteDriveAccount(email),
    onSuccess: () => {
      setDriveMsg("계정이 삭제되었습니다.");
      void queryClient.invalidateQueries({ queryKey: ["drive-config"] });
    },
  });

  const driveSyncMutation = useMutation({
    mutationFn: (useMock: boolean) => api.syncDrivePdfs(useMock),
    onSuccess: (res) => {
      const detail = res.results
        .map((r) =>
          r.status === "OK"
            ? `${r.label}: ${r.date_folder}/${r.file_name} (${r.created_count}건 추가)`
            : `${r.label}: ${r.error || r.status}`,
        )
        .join(" | ");
      setDriveMsg(`PDF 동기화 완료 (신규 후보 ${res.total_created}건) — ${detail}`);
      void queryClient.invalidateQueries({ queryKey: ["candidates"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
    onError: (e) => setDriveMsg(e instanceof ApiError ? e.message : "PDF 동기화 실패"),
  });

  const logoutMutation = useMutation({
    mutationFn: api.logout,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["auth-me"] });
    },
  });

  const safety = settingsQuery.data?.safety;
  const paused = settingsQuery.data?.global_pause.paused ?? false;
  const tossResult = tossCheckMutation.data;
  const threadsResult = threadsCheckMutation.data;
  const drive = driveQuery.data;

  const handleAddSource = () => {
    if (!drive || !newPath.trim()) return;
    const label = newLabel.trim() || newPath.trim();
    const next: DrivePdfSource[] = [
      ...drive.sources,
      {
        id: `src_${Date.now()}`,
        label,
        path: newPath.trim(),
        enabled: true,
      },
    ];
    driveUpdateMutation.mutate({ sources: next });
    setNewLabel("");
    setNewPath("");
  };

  const handleToggleSource = (id: string) => {
    if (!drive) return;
    const next = drive.sources.map((s) => (s.id === id ? { ...s, enabled: !s.enabled } : s));
    driveUpdateMutation.mutate({ sources: next });
  };

  const handleRemoveSource = (id: string) => {
    if (!drive) return;
    const next = drive.sources.filter((s) => s.id !== id);
    driveUpdateMutation.mutate({ sources: next });
  };

  return (
    <div className="space-y-4">
      <h1 className="text-lg font-bold text-slate-900">설정 및 연동 관리</h1>

      <section className="rounded-xl border border-slate-200 bg-white p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">Google Drive PDF 연동 및 경로 설정</h2>
            <p className="text-xs text-slate-500">
              설정된 경로 하위의 최신 <code className="font-mono">yyyy-mm-dd</code> 폴더 → 최신{" "}
              <code className="font-mono">hh-mm.pdf</code> 파일을 읽어 후보를 자동 등록합니다.
            </p>
          </div>
          <Badge variant={drive?.active_account ? "ok" : "mock"}>
            {drive?.active_account || "계정 미연결"}
          </Badge>
        </div>

        <div className="space-y-2 rounded-lg bg-slate-50 p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs font-semibold text-slate-700">
              연결된 구글 계정 (저장 파일: {drive?.accounts_file_name ?? "gdrive_accounts.json"})
            </span>
            <button
              type="button"
              disabled={driveOAuthMutation.isPending}
              onClick={() => driveOAuthMutation.mutate()}
              className="min-h-11 rounded-lg bg-slate-900 px-3 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
            >
              구글 계정 연결 / 변경 (OAuth)
            </button>
          </div>
          {!drive?.oauth_configured && (
            <p className="text-xs text-amber-800">
              실제 구글 로그인을 사용하려면 로컬 <code className="font-mono">.env</code>에{" "}
              <code className="font-mono">GOOGLE_DRIVE_CLIENT_ID</code>,{" "}
              <code className="font-mono">GOOGLE_DRIVE_CLIENT_SECRET</code>을 설정하세요.
            </p>
          )}
          {(drive?.accounts ?? []).length > 0 && (
            <div className="space-y-1.5">
              {drive!.accounts.map((acc) => (
                <div
                  key={acc.email}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs"
                >
                  <label className="flex items-center gap-2 font-medium text-slate-900">
                    <input
                      type="radio"
                      name="active_drive_account"
                      checked={drive!.active_account === acc.email}
                      onChange={() => driveUpdateMutation.mutate({ active_account: acc.email })}
                    />
                    {acc.email}
                  </label>
                  <button
                    type="button"
                    onClick={() => driveDeleteAccountMutation.mutate(acc.email)}
                    className="text-xs font-semibold text-rose-700 hover:underline"
                  >
                    삭제
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="space-y-2">
          <p className="text-xs font-semibold text-slate-700">PDF 탐색 경로 목록</p>
          {(drive?.sources ?? []).map((src) => (
            <div
              key={src.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 px-3 py-2 text-xs"
            >
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={src.enabled}
                  onChange={() => handleToggleSource(src.id)}
                />
                <span className="font-semibold text-slate-900">{src.label}</span>
                <span className="font-mono text-slate-600">{src.path}</span>
              </label>
              <button
                type="button"
                onClick={() => handleRemoveSource(src.id)}
                className="text-xs text-rose-700 hover:underline"
              >
                삭제
              </button>
            </div>
          ))}

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            <input
              type="text"
              placeholder="표시 이름 (예: 커스텀 핫딜)"
              value={newLabel}
              onChange={(e) => setNewLabel(e.target.value)}
              className="min-h-11 rounded-lg border border-slate-300 px-3 text-xs"
            />
            <input
              type="text"
              placeholder="경로 (예: a > b 또는 hotdealmoa > jirumAlarm > toss)"
              value={newPath}
              onChange={(e) => setNewPath(e.target.value)}
              className="min-h-11 rounded-lg border border-slate-300 px-3 text-xs"
            />
            <button
              type="button"
              disabled={driveUpdateMutation.isPending || !newPath.trim()}
              onClick={handleAddSource}
              className="min-h-11 rounded-lg border border-slate-300 bg-slate-50 px-3 text-xs font-semibold text-slate-800 hover:bg-slate-100 disabled:opacity-50"
            >
              + 경로 추가
            </button>
          </div>
        </div>

        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            disabled={driveSyncMutation.isPending || !drive?.active_account}
            onClick={() => driveSyncMutation.mutate(false)}
            className="min-h-11 rounded-lg bg-emerald-700 px-4 text-xs font-semibold text-white hover:bg-emerald-800 disabled:opacity-50"
          >
            {driveSyncMutation.isPending ? "동기화 중..." : "Google Drive 최신 PDF 가져오기"}
          </button>
          <button
            type="button"
            disabled={driveSyncMutation.isPending}
            onClick={() => driveSyncMutation.mutate(true)}
            className="min-h-11 rounded-lg border border-slate-300 px-4 text-xs font-semibold text-slate-800 hover:bg-slate-50 disabled:opacity-50"
          >
            샘플 Mock PDF로 테스트
          </button>
        </div>

        {driveMsg && (
          <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-800">
            {driveMsg}
          </div>
        )}
      </section>

      <section className="rounded-xl border border-slate-200 bg-white p-4 space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold text-slate-900">외부 연동 안전 게이트</h2>
          <Badge variant="mock">{safety?.provider_mode.toUpperCase() ?? "MOCK"}</Badge>
        </div>
        <dl className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-2">
          <div className="flex justify-between rounded-lg bg-slate-50 px-3 py-2">
            <dt>실제 게시 (LIVE_PUBLISH)</dt>
            <dd className="font-semibold">{safety?.live_publish ? "ON" : "OFF"}</dd>
          </div>
          <div className="flex justify-between rounded-lg bg-slate-50 px-3 py-2">
            <dt>토스 실호출 (TOSS_LIVE_ENABLED)</dt>
            <dd className="font-semibold">{safety?.toss_live_enabled ? "ON" : "OFF"}</dd>
          </div>
          <div className="flex justify-between rounded-lg bg-slate-50 px-3 py-2">
            <dt>자동 수집 (AUTO_COLLECT)</dt>
            <dd className="font-semibold">{safety?.auto_collect ? "ON" : "OFF"}</dd>
          </div>
          <div className="flex justify-between rounded-lg bg-slate-50 px-3 py-2">
            <dt>실 Drive 수신 (TREND_IMPORT)</dt>
            <dd className="font-semibold">{safety?.trend_import_enabled ? "ON" : "OFF"}</dd>
          </div>
        </dl>
      </section>

      <section className="rounded-xl border border-slate-200 bg-white p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">토스 쉐어링크 연동 상태</h2>
            <p className="text-xs text-slate-500">
              로컬 한도: {safety?.toss_local_rps ?? 1} rps · 일일 링크 {safety?.toss_daily_link_limit ?? 20}건
            </p>
          </div>
          <button
            type="button"
            disabled={tossCheckMutation.isPending}
            onClick={() => tossCheckMutation.mutate()}
            className="min-h-11 rounded-lg bg-slate-900 px-4 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
          >
            {tossCheckMutation.isPending ? "점검 중..." : "토스 연결 점검"}
          </button>
        </div>

        {tossResult && (
          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant={tossResult.health_ok ? "ok" : "mock"}>{tossResult.status}</Badge>
              <span>모드: {tossResult.mode}</span>
              <span>
                조회 권한:{" "}
                {tossResult.read_capability === null
                  ? "미확인"
                  : tossResult.read_capability
                    ? "허용"
                    : "없음(PDF/수동 유지)"}
              </span>
            </div>
            <p className="text-slate-700">{tossResult.detail}</p>
          </div>
        )}
      </section>

      <section className="rounded-xl border border-slate-200 bg-white p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">Threads 게시 연동 상태</h2>
            <p className="text-xs text-slate-500">
              안전 글자수: 450자 · 일일 상한 5건 · 60분 간격 · 실게시 기본 OFF
            </p>
          </div>
          <button
            type="button"
            disabled={threadsCheckMutation.isPending}
            onClick={() => threadsCheckMutation.mutate()}
            className="min-h-11 rounded-lg bg-slate-900 px-4 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
          >
            {threadsCheckMutation.isPending ? "점검 중..." : "Threads 연결 점검"}
          </button>
        </div>

        {threadsResult && (
          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant={threadsResult.health_ok ? "ok" : "mock"}>{threadsResult.status}</Badge>
              <span>모드: {threadsResult.mode}</span>
              <span>실게시: {threadsResult.live_enabled ? "ON" : "OFF"}</span>
            </div>
            <p className="text-slate-700">{threadsResult.detail}</p>
          </div>
        )}
      </section>

      <section className="flex flex-wrap gap-3 rounded-xl border border-slate-200 bg-white p-4">
        <button
          type="button"
          disabled={pauseMutation.isPending}
          onClick={() => pauseMutation.mutate(!paused)}
          className={`min-h-11 rounded-lg px-4 text-xs font-semibold text-white ${
            paused ? "bg-emerald-700" : "bg-rose-700"
          }`}
        >
          {paused ? "글로벌 일시정지 해제" : "글로벌 일시정지 켜기"}
        </button>
        <button
          type="button"
          disabled={logoutMutation.isPending}
          onClick={() => logoutMutation.mutate()}
          className="min-h-11 rounded-lg border border-slate-300 px-4 text-xs font-semibold text-slate-800 hover:bg-slate-50"
        >
          로그아웃
        </button>
      </section>
    </div>
  );
}

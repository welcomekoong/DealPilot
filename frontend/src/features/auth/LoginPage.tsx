import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Badge } from "../../components/ui/Badge";
import { api, ApiError } from "../../lib/api";

export function LoginPage() {
  const queryClient = useQueryClient();
  const [login, setLogin] = useState("");
  const [password, setPassword] = useState("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const mutation = useMutation({
    mutationFn: () => api.login(login.trim(), password),
    onSuccess: () => {
      setErrorMsg(null);
      void queryClient.invalidateQueries({ queryKey: ["auth-me"] });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : "로그인에 실패했습니다.");
    },
  });

  const guestMutation = useMutation({
    mutationFn: () => api.guestLogin(),
    onSuccess: () => {
      setErrorMsg(null);
      void queryClient.invalidateQueries({ queryKey: ["auth-me"] });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : "게스트 로그인에 실패했습니다.");
    },
  });

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!login.trim() || !password) return;
    mutation.mutate();
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-100 p-4">
      <div className="w-full max-w-sm rounded-2xl border border-slate-200 bg-white p-6 shadow-xs">
        <div className="flex items-center justify-between">
          <h1 className="text-xl font-bold text-slate-900">DealPilot 로그인</h1>
          <Badge variant="mock">로컬 관제</Badge>
        </div>
        <p className="mt-1 text-xs text-slate-500">
          1인 관리자 전용 비공개 관제 화면입니다.
        </p>

        <form onSubmit={handleSubmit} className="mt-5 space-y-4">
          <div>
            <label htmlFor="login" className="block text-xs font-medium text-slate-700">
              관리자 아이디
            </label>
            <input
              id="login"
              name="login"
              type="text"
              autoComplete="username"
              required
              value={login}
              onChange={(e) => setLogin(e.target.value)}
              className="mt-1 min-h-11 w-full rounded-lg border border-slate-300 px-3 text-sm focus:border-slate-900 focus:outline-none"
            />
          </div>
          <div>
            <label htmlFor="password" className="block text-xs font-medium text-slate-700">
              비밀번호
            </label>
            <input
              id="password"
              name="password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="mt-1 min-h-11 w-full rounded-lg border border-slate-300 px-3 text-sm focus:border-slate-900 focus:outline-none"
            />
          </div>

          {errorMsg && (
            <div
              role="alert"
              className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800"
            >
              {errorMsg}
            </div>
          )}

          <button
            type="submit"
            disabled={mutation.isPending || guestMutation.isPending}
            className="min-h-11 w-full rounded-lg bg-slate-900 px-4 text-sm font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
          >
            {mutation.isPending ? "로그인 중..." : "로그인"}
          </button>

          <button
            type="button"
            onClick={() => guestMutation.mutate()}
            disabled={mutation.isPending || guestMutation.isPending}
            className="min-h-11 w-full rounded-lg border border-slate-300 bg-white px-4 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            {guestMutation.isPending ? "게스트 입장 중..." : "게스트로 로그인 (둘러보기)"}
          </button>
        </form>
      </div>
    </div>
  );
}

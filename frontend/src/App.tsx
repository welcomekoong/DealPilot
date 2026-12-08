import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckSquare,
  Clock,
  Home,
  Package,
  Settings,
  TrendingUp,
} from "lucide-react";
import { NavLink, Route, Routes } from "react-router-dom";
import { Badge } from "./components/ui/Badge";
import { LoginPage } from "./features/auth/LoginPage";
import { DashboardPage } from "./features/dashboard/DashboardPage";
import { PostsPage } from "./features/posts/PostsPage";
import { ProductsPage } from "./features/products/ProductsPage";
import { QueuePage } from "./features/queue/QueuePage";
import { ReviewPage } from "./features/review/ReviewPage";
import { SettingsPage } from "./features/settings/SettingsPage";
import { TrendsPage } from "./features/trends/TrendsPage";
import { api } from "./lib/api";

const NAV_ITEMS = [
  { to: "/", label: "홈", icon: Home },
  { to: "/trends", label: "검색어", icon: TrendingUp },
  { to: "/products", label: "후보", icon: Package },
  { to: "/review", label: "검토", icon: CheckSquare },
  { to: "/queue", label: "예약", icon: Clock },
  { to: "/settings", label: "설정", icon: Settings },
];

export function App() {
  const queryClient = useQueryClient();
  const authQuery = useQuery({
    queryKey: ["auth-me"],
    queryFn: api.me,
    retry: false,
  });
  const logoutMutation = useMutation({
    mutationFn: api.logout,
    onSuccess: () => {
      queryClient.clear();
      void queryClient.invalidateQueries({ queryKey: ["auth-me"] });
    },
  });

  if (authQuery.isLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-600">
        인증 상태를 확인하는 중입니다...
      </div>
    );
  }

  if (authQuery.isError || !authQuery.data) {
    return <LoginPage />;
  }

  const isGuest = authQuery.data.role === "guest" || authQuery.data.login === "guest";

  return (
    <div className="min-h-screen bg-slate-50 pb-20 md:flex md:pb-0">
      <aside className="hidden w-56 shrink-0 border-r border-slate-200 bg-white p-4 md:block">
        <div className="mb-6">
          <p className="text-base font-bold text-slate-900">DealPilot</p>
          <p className="text-xs text-slate-500">
            {isGuest ? "게스트 (읽기 전용)" : authQuery.data.login}
          </p>
          <div className="mt-1.5 flex flex-wrap gap-1">
            <Badge variant="mock">시뮬레이션 모드</Badge>
            {isGuest && <Badge variant="warn">읽기 전용</Badge>}
          </div>
          {isGuest && (
            <button
              type="button"
              onClick={() => logoutMutation.mutate()}
              disabled={logoutMutation.isPending}
              className="mt-2 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              관리자 로그인으로 전환
            </button>
          )}
        </div>
        <nav className="space-y-1" aria-label="주 메뉴">
          {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/"}
              className={({ isActive }) =>
                `flex min-h-11 items-center gap-2.5 rounded-lg px-3 text-sm font-medium ${
                  isActive
                    ? "bg-slate-900 text-white"
                    : "text-slate-700 hover:bg-slate-100"
                }`
              }
            >
              <Icon className="h-4 w-4" aria-hidden="true" />
              <span>{label}</span>
            </NavLink>
          ))}
        </nav>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-10 flex items-center justify-between border-b border-slate-200 bg-white/95 px-4 py-3 backdrop-blur md:hidden">
          <span className="text-base font-bold text-slate-900">DealPilot</span>
          <div className="flex items-center gap-2">
            {isGuest ? (
              <>
                <Badge variant="warn">게스트</Badge>
                <button
                  type="button"
                  onClick={() => logoutMutation.mutate()}
                  disabled={logoutMutation.isPending}
                  className="rounded-md border border-slate-300 px-2 py-1 text-xs font-medium text-slate-700"
                >
                  관리자 로그인
                </button>
              </>
            ) : (
              <Badge variant="mock">시뮬레이션 (MOCK)</Badge>
            )}
          </div>
        </header>

        <main className="mx-auto w-full max-w-5xl flex-1 p-4 md:p-6">
          <Routes>
            <Route path="/" element={<DashboardPage />} />
            <Route path="/trends" element={<TrendsPage />} />
            <Route path="/products" element={<ProductsPage />} />
            <Route path="/review" element={<ReviewPage />} />
            <Route path="/queue" element={<QueuePage />} />
            <Route path="/posts" element={<PostsPage />} />
            <Route path="/settings" element={<SettingsPage />} />
          </Routes>
        </main>
      </div>

      <nav
        aria-label="모바일 하단 메뉴"
        className="fixed right-0 bottom-0 left-0 z-20 grid grid-cols-5 border-t border-slate-200 bg-white md:hidden"
      >
        {NAV_ITEMS.slice(0, 5).map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            end={to === "/"}
            className={({ isActive }) =>
              `flex min-h-14 flex-col items-center justify-center gap-1 text-xs font-medium ${
                isActive ? "text-slate-900" : "text-slate-500"
              }`
            }
          >
            <Icon className="h-5 w-5" aria-hidden="true" />
            <span>{label}</span>
          </NavLink>
        ))}
      </nav>
    </div>
  );
}

export default App;

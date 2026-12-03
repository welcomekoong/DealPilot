import type { ReactNode } from "react";

type BadgeVariant = "neutral" | "mock" | "ok" | "warn";

const VARIANT_CLASSES: Record<BadgeVariant, string> = {
  neutral: "bg-slate-100 text-slate-700 border-slate-200",
  mock: "bg-amber-100 text-amber-900 border-amber-300",
  ok: "bg-emerald-100 text-emerald-900 border-emerald-300",
  warn: "bg-rose-100 text-rose-900 border-rose-300",
};

interface BadgeProps {
  variant?: BadgeVariant;
  children: ReactNode;
}

export function Badge({ variant = "neutral", children }: BadgeProps) {
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium ${VARIANT_CLASSES[variant]}`}
    >
      {children}
    </span>
  );
}

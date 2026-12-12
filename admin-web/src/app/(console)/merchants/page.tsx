import { Badge, ErrorPanel, PageHeader } from "@/components/ui";
import { ApiError, getMe, getMerchants } from "@/lib/api";
import { formatDateTime, formatRupees, hasRole } from "@/lib/format";
import type { MerchantDiscount } from "@/lib/types";

import { DiscountDecision, ProposeDiscountForm } from "./forms";

const STATUS_TONE = { pending: "amber", approved: "green", rejected: "red", withdrawn: "grey" } as const;

export default async function MerchantsPage() {
  let merchants, me;
  try {
    [merchants, me] = await Promise.all([getMerchants(), getMe()]);
  } catch (error) {
    if (error instanceof ApiError) return <ErrorPanel message={error.message} />;
    throw error;
  }
  const canPropose = hasRole(me, "platform_admin") || hasRole(me, "operations");
  const canDecide = hasRole(me, "compliance") || hasRole(me, "security_approver");

  return (
    <>
      <PageHeader
        title="Merchants"
        description="The catalogue the deals assistant recommends from. A discount is shown to customers only after a second admin approves it."
      />
      {merchants.length === 0 && (
        <p className="muted">
          No merchants yet. Run <code className="font-mono">uv run python -m paymentsapp.cli seed-demo-merchants</code> in backend/.
        </p>
      )}
      <div className="space-y-4">
        {merchants.map((m) => (
          <section key={m.id} className="card">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="font-semibold">{m.name}</h2>
                <p className="text-sm text-zinc-600">
                  <span className="font-mono">{m.upi_id}</span> · {m.area}, {m.city} · {m.category}
                  {m.rating !== null && <> · ★ {m.rating.toFixed(1)}</>}
                </p>
              </div>
              <Badge tone={m.active ? "green" : "grey"}>{m.active ? "active" : "inactive"}</Badge>
            </div>

            <table className="mt-3 w-full text-sm">
              <tbody>
                {m.items.map((i) => (
                  <tr key={i.id} className="border-t border-zinc-100">
                    <td className="py-1.5">{i.name}</td>
                    <td className="py-1.5 text-right font-medium">{formatRupees(i.price)}</td>
                    <td className="py-1.5 pl-4 text-xs text-zinc-500">{i.tags.join(", ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>

            <h3 className="mt-4 text-sm font-semibold">Discounts</h3>
            {m.discounts.length === 0 && <p className="muted text-sm">None.</p>}
            <ul className="space-y-2">
              {m.discounts.map((d) => (
                <li key={d.id} className="rounded-md bg-zinc-50 p-3 text-sm">
                  <DiscountLine d={d} />
                  <DiscountDecision
                    discountId={d.id}
                    pending={d.status === "pending"}
                    canDecide={canDecide && d.proposed_by !== me.id}
                    canWithdraw={canPropose && (d.status === "pending" || d.live)}
                  />
                </li>
              ))}
            </ul>
            {canPropose && <ProposeDiscountForm merchantId={m.id} />}
          </section>
        ))}
      </div>
    </>
  );
}

function DiscountLine({ d }: { d: MerchantDiscount }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="font-semibold">{d.percent}% off</span>
      <Badge tone={STATUS_TONE[d.status]}>{d.live ? "live" : d.status}</Badge>
      <span className="muted">
        {formatDateTime(d.starts_at)} – {formatDateTime(d.ends_at)} · {d.reason}
        {d.proposed_by === "seed" && " · demo data"}
        {d.decision_note && ` · note: ${d.decision_note}`}
      </span>
    </div>
  );
}

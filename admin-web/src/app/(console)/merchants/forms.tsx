"use client";

import { useActionState } from "react";

import { decideDiscount, proposeDiscount, type FormState } from "@/app/actions";
import { SubmitButton } from "@/components/submit-button";
import { Notice } from "@/components/ui";

export function ProposeDiscountForm({ merchantId }: { merchantId: string }) {
  const [state, action] = useActionState<FormState, FormData>(proposeDiscount.bind(null, merchantId), {});
  return (
    <form action={action} className="mt-3 grid gap-2 sm:grid-cols-[6rem_6rem_1fr_auto] sm:items-end">
      <div>
        <label className="label" htmlFor={`percent-${merchantId}`}>
          % off
        </label>
        <input id={`percent-${merchantId}`} name="percent" type="number" min={1} max={50} className="input" required />
      </div>
      <div>
        <label className="label" htmlFor={`days-${merchantId}`}>
          Days
        </label>
        <input id={`days-${merchantId}`} name="days" type="number" min={1} max={90} defaultValue={30} className="input" required />
      </div>
      <div>
        <label className="label" htmlFor={`reason-${merchantId}`}>
          Reason
        </label>
        <input id={`reason-${merchantId}`} name="reason" className="input" placeholder="e.g. weekend dessert promotion" required />
      </div>
      <SubmitButton variant="secondary">Propose</SubmitButton>
      {state.error && <div className="sm:col-span-4"><Notice tone="error">{state.error}</Notice></div>}
      {state.message && <div className="sm:col-span-4"><Notice tone="success">{state.message}</Notice></div>}
    </form>
  );
}

export function DiscountDecision({ discountId, canDecide, canWithdraw, pending }: {
  discountId: string;
  canDecide: boolean;
  canWithdraw: boolean;
  pending: boolean;
}) {
  const [approveState, approve] = useActionState<FormState, FormData>(decideDiscount.bind(null, discountId, "approve"), {});
  const [rejectState, reject] = useActionState<FormState, FormData>(decideDiscount.bind(null, discountId, "reject"), {});
  const [withdrawState, withdraw] = useActionState<FormState, FormData>(decideDiscount.bind(null, discountId, "withdraw"), {});
  const state = [approveState, rejectState, withdrawState].find((s) => s.error || s.message) ?? {};
  return (
    <div className="mt-2 space-y-2">
      {pending && canDecide && (
        <div className="flex flex-wrap items-center gap-2">
          <form action={approve}>
            <SubmitButton>Approve</SubmitButton>
          </form>
          <form action={reject} className="flex gap-2">
            <input name="note" className="input" placeholder="Reason to reject" />
            <SubmitButton variant="danger">Reject</SubmitButton>
          </form>
        </div>
      )}
      {canWithdraw && (
        <form action={withdraw}>
          <SubmitButton variant="secondary">Withdraw</SubmitButton>
        </form>
      )}
      {state.error && <Notice tone="error">{state.error}</Notice>}
      {state.message && <Notice tone="success">{state.message}</Notice>}
    </div>
  );
}

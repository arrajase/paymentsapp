import { router, Stack, useFocusEffect } from "expo-router";
import { useCallback, useState } from "react";
import { Linking, Pressable, Text, View } from "react-native";

import { api, ApiError } from "@/core/api/client";
import type { InsightCard, Insights } from "@/core/api/types";
import { Body, Button, Card, colors, Loading, Message, Row, Screen, Title } from "@/ui/components";
import { errorMessage } from "@/ui/errors";
import { formatRupees } from "@/ui/money";

/**
 * AI spend insights (plan M10, M11): this month's spending by category and short cards about what changed. The
 * figures are computed by the backend; the AI only words them. Needs the AI insights consent, and optionally the
 * bank's approval to include the linked bank account.
 */
export default function InsightsScreen() {
  const [data, setData] = useState<Insights | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => {
    setError(null);
    api<Insights>("/v1/insights", { auth: true }).then(setData, (e) => setError(errorMessage(e)));
  }, []);
  useFocusEffect(load);

  async function act(name: string, call: () => Promise<Insights | void>) {
    setError(null);
    setBusy(name);
    try {
      const result = await call();
      if (result) setData(result);
      else load();
    } catch (e) {
      setError(e instanceof ApiError && e.status === 429 ? "You've refreshed a few times already. Try again later." : errorMessage(e));
    } finally {
      setBusy(null);
    }
  }

  if (!data && !error) return <Loading />;

  if (data && !data.enabled) {
    return (
      <Screen>
        <Stack.Screen options={{ title: "Insights" }} />
        <Title>{data.notice.title}</Title>
        <Body>{data.notice.summary}</Body>
        <Body muted>
          Figures are worked out by paymentsapp. An AI model only writes the sentences, from category totals: it never
          sees your name, mobile number or UPI IDs.
        </Body>
        {error && <Message tone="error">{error}</Message>}
        <Button
          title="Turn on insights"
          loading={busy === "on"}
          onPress={() =>
            act("on", () =>
              api<void>(`/v1/consents/${data.notice.purpose}`, {
                method: "POST",
                body: { notice_version: data.notice.version },
                auth: true,
              }),
            )
          }
        />
      </Screen>
    );
  }

  const summary = data?.summary;
  const change = summary ? summary.spend_this_month - summary.spend_same_days_last_month : 0;

  return (
    <Screen>
      <Stack.Screen options={{ title: "Insights" }} />
      {error && <Message tone="error">{error}</Message>}
      {summary && (
        <Card>
          <Body muted>Spent in {summary.month}</Body>
          <Text style={{ fontSize: 30, fontWeight: "700", color: colors.text }}>{formatRupees(summary.spend_this_month)}</Text>
          {summary.spend_same_days_last_month > 0 && (
            <Body muted>
              {`${change >= 0 ? formatRupees(change) + " more" : formatRupees(-change) + " less"} than by this day last month`}
            </Body>
          )}
          {summary.categories.map((c) => (
            <View key={c.category} style={{ gap: 4 }}>
              <Row label={c.label} value={formatRupees(c.amount)} />
              <View style={{ height: 6, borderRadius: 3, backgroundColor: "#e4e4e7" }}>
                <View style={{ height: 6, borderRadius: 3, width: `${Math.max(c.share, 2)}%`, backgroundColor: colors.primary }} />
              </View>
            </View>
          ))}
          {summary.categories.length === 0 && <Body muted>No spending yet this month.</Body>}
        </Card>
      )}

      {data?.cards.map((card) => (
        <InsightCardView
          key={card.id}
          card={card}
          onFeedback={(useful) =>
            act(`fb-${card.id}`, () => api<void>(`/v1/insights/${card.id}/feedback`, { method: "POST", body: { useful }, auth: true }))
          }
        />
      ))}
      {data && data.cards.length === 0 && <Body muted>Nothing stands out yet. Insights appear as you use your wallet.</Body>}

      {data && (
        <Card>
          <Text style={{ fontWeight: "600", color: colors.text }}>Your bank account</Text>
          {data.bank.status === "none" && (
            <>
              <Body muted>Include your linked bank account for a fuller picture. You approve it at your bank, and can stop it any time.</Body>
              <Button
                title="Include my bank account"
                variant="secondary"
                loading={busy === "bank"}
                onPress={() => act("bank", () => api<void>("/v1/insights/bank", { method: "POST", auth: true }))}
              />
            </>
          )}
          {data.bank.status === "pending" && (
            <>
              <Body>
                Approve the paymentsapp statement request on MockBank: sign in, open App Permissions and allow it with your UPI PIN.
              </Body>
              {data.bank.approve_at && <Button title="Open MockBank" onPress={() => Linking.openURL(data.bank.approve_at!)} />}
              <Button title="I've approved it" variant="secondary" onPress={load} />
            </>
          )}
          {data.bank.status === "active" && (
            <>
              <Body muted>Included: {data.bank.upi_id_masked}</Body>
              <Button
                title="Stop including it"
                variant="secondary"
                loading={busy === "nobank"}
                onPress={() => act("nobank", () => api<void>("/v1/insights/bank", { method: "DELETE", auth: true }))}
              />
            </>
          )}
        </Card>
      )}

      <Button
        title="Refresh"
        variant="secondary"
        loading={busy === "refresh"}
        onPress={() => act("refresh", () => api<Insights>("/v1/insights/refresh", { method: "POST", auth: true }))}
      />
      {data?.last_updated && <Body muted>Updated {new Date(data.last_updated).toLocaleString("en-IN")}</Body>}
      <Button title="Turn insights off" variant="secondary" onPress={() => router.push("/consents")} />
    </Screen>
  );
}

function InsightCardView({ card, onFeedback }: { card: InsightCard; onFeedback: (useful: boolean) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <Card>
      <Text style={{ fontSize: 17, fontWeight: "700", color: colors.text }}>{card.title}</Text>
      <Body>{card.body}</Body>
      <Pressable onPress={() => setOpen((o) => !o)} accessibilityRole="button">
        <Text style={{ color: colors.primary, fontWeight: "600" }}>{open ? "Hide the figures" : "How was this calculated?"}</Text>
      </Pressable>
      {open && (
        <View style={{ gap: 4 }}>
          {card.facts.map((f) => (
            <Row key={f.label} label={f.label} value={f.value} />
          ))}
          <Body muted>
            {card.written_by === "ai"
              ? "Figures worked out by paymentsapp from your transactions; the sentence was written by an AI model."
              : "Figures and sentence worked out by paymentsapp from your transactions."}
          </Body>
        </View>
      )}
      <View style={{ flexDirection: "row", gap: 16 }}>
        <Pressable onPress={() => onFeedback(true)} accessibilityRole="button" accessibilityLabel="Useful">
          <Text style={{ color: colors.muted }}>👍 Useful</Text>
        </Pressable>
        <Pressable onPress={() => onFeedback(false)} accessibilityRole="button" accessibilityLabel="Not useful">
          <Text style={{ color: colors.muted }}>👎 Not useful</Text>
        </Pressable>
      </View>
    </Card>
  );
}

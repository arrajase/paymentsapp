import * as Crypto from "expo-crypto";
import { router, Stack, useFocusEffect } from "expo-router";
import { useCallback, useState } from "react";
import { Pressable, Text, View } from "react-native";

import { api, ApiError } from "@/core/api/client";
import type { DealMessage, DealOption, Deals } from "@/core/api/types";
import { Body, Button, Card, colors, Field, Loading, Message, Screen, Title } from "@/ui/components";
import { errorMessage } from "@/ui/errors";
import { formatRupees } from "@/ui/money";

const EXAMPLES = ["I'm craving cakes", "Dinner under ₹300", "Something cheaper"];

/**
 * The deals assistant (plan M12): ask for food or treats in your own words and get up to three options from shops
 * in your chosen area that fit your wallet and usual spending. The backend picks and ranks the options; an AI model
 * only reads the request and words the reply. "Pay" opens the normal Pay screen, prefilled.
 */
export default function DealsScreen() {
  const [data, setData] = useState<Deals | null>(null);
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [choosing, setChoosing] = useState(false);

  const load = useCallback(() => {
    setError(null);
    api<Deals>("/v1/deals", { auth: true }).then(setData, (e) => setError(errorMessage(e)));
  }, []);
  useFocusEffect(load);

  async function act(name: string, call: () => Promise<unknown>) {
    setError(null);
    setBusy(name);
    try {
      await call();
      load();
    } catch (e) {
      setError(e instanceof ApiError && e.status === 429 ? "That's a lot of questions. Try again in a little while." : errorMessage(e));
    } finally {
      setBusy(null);
    }
  }

  async function send(message: string) {
    const trimmed = message.trim();
    if (!trimmed || !data) return;
    setError(null);
    setBusy("send");
    const mine: DealMessage = {
      id: `local-${Crypto.randomUUID()}`,
      role: "customer",
      text: trimmed,
      options: [],
      written_by: null,
      created_at: "",
    };
    setData({ ...data, messages: [...data.messages, mine] });
    setText("");
    try {
      const reply = await api<DealMessage>("/v1/deals/chat", { method: "POST", body: { text: trimmed }, auth: true });
      setData((d) => (d ? { ...d, messages: [...d.messages, reply] } : d));
    } catch (e) {
      setData((d) => (d ? { ...d, messages: d.messages.filter((m) => m.id !== mine.id) } : d));
      setText(trimmed);
      setError(e instanceof ApiError && e.status === 429 ? "That's a lot of questions. Try again in a little while." : errorMessage(e));
    } finally {
      setBusy(null);
    }
  }

  if (!data && !error) return <Loading />;

  if (data && !data.enabled) {
    return (
      <Screen>
        <Stack.Screen options={{ title: "Deals" }} />
        <Title>{data.notice.title}</Title>
        <Body>{data.notice.summary}</Body>
        {error && <Message tone="error">{error}</Message>}
        <Button
          title="Turn on personalised offers"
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

  if (data && (!data.location || choosing)) {
    return (
      <Screen>
        <Stack.Screen options={{ title: "Deals" }} />
        <Title>Where should we look?</Title>
        <Body muted>Pick the area you want offers for. We never use your phone&apos;s location.</Body>
        {error && <Message tone="error">{error}</Message>}
        {Object.entries(data.locations).map(([city, areas]) => (
          <Card key={city}>
            <Text style={{ fontWeight: "600", color: colors.text }}>{city}</Text>
            <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8 }}>
              {areas.map((area) => {
                const current = data.location?.city === city && data.location?.area === area;
                return (
                  <Chip
                    key={area}
                    label={area}
                    selected={current}
                    onPress={() =>
                      act(`loc-${area}`, async () => {
                        await api("/v1/deals/location", { method: "PUT", body: { city, area }, auth: true });
                        setChoosing(false);
                      })
                    }
                  />
                );
              })}
            </View>
          </Card>
        ))}
        {data.location && <Button title="Cancel" variant="secondary" onPress={() => setChoosing(false)} />}
      </Screen>
    );
  }

  return (
    <Screen>
      <Stack.Screen options={{ title: "Deals" }} />
      {data?.location && (
        <View style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center" }}>
          <Body muted>
            {data.location.area}, {data.location.city}
          </Body>
          <Pressable onPress={() => setChoosing(true)} hitSlop={8}>
            <Text style={{ color: colors.primary, fontWeight: "600" }}>Change</Text>
          </Pressable>
        </View>
      )}

      {data?.messages.length === 0 && (
        <Card>
          <Body>Tell me what you feel like eating. I&apos;ll find something nearby that fits your wallet.</Body>
          <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8 }}>
            {EXAMPLES.slice(0, 2).map((e) => (
              <Chip key={e} label={e} onPress={() => send(e)} />
            ))}
          </View>
        </Card>
      )}

      {data?.messages.map((m) => (m.role === "customer" ? <Bubble key={m.id} text={m.text} mine /> : <Reply key={m.id} message={m} />))}
      {busy === "send" && <Loading />}
      {error && <Message tone="error">{error}</Message>}

      <Field
        label="Ask for something"
        value={text}
        onChangeText={setText}
        placeholder={EXAMPLES[0]}
        returnKeyType="send"
        onSubmitEditing={() => send(text)}
        maxLength={500}
      />
      <Button title="Send" onPress={() => send(text)} loading={busy === "send"} disabled={!text.trim()} />
      {!!data?.messages.length && (
        <Button
          title="Clear chat"
          variant="secondary"
          loading={busy === "clear"}
          onPress={() => act("clear", () => api<void>("/v1/deals/chat", { method: "DELETE", auth: true }))}
        />
      )}
      <Body muted>
        Suggestions are ranked for you, from your wallet balance, usual spending and the shops you&apos;ve paid. Shops
        can&apos;t pay to appear here. Switch suggestions off in Privacy and consents.
      </Body>
    </Screen>
  );
}

function Bubble({ text, mine }: { text: string; mine?: boolean }) {
  return (
    <View
      style={{
        alignSelf: mine ? "flex-end" : "flex-start",
        maxWidth: "85%",
        backgroundColor: mine ? colors.primary : colors.card,
        borderColor: colors.border,
        borderWidth: mine ? 0 : 1,
        borderRadius: 14,
        paddingVertical: 8,
        paddingHorizontal: 12,
      }}
    >
      <Text style={{ color: mine ? colors.primaryText : colors.text, fontSize: 15 }}>{text}</Text>
    </View>
  );
}

function Reply({ message }: { message: DealMessage }) {
  return (
    <View style={{ gap: 8 }}>
      <Bubble text={message.text} />
      {message.options.map((o) => (
        <OptionCard key={o.item_id ?? o.upi_id} option={o} />
      ))}
    </View>
  );
}

function OptionCard({ option }: { option: DealOption }) {
  const rupees = (option.net_price / 100).toFixed(option.net_price % 100 === 0 ? 0 : 2);
  return (
    <Card>
      {option.kind === "usual" && <Text style={{ color: colors.primary, fontWeight: "600" }}>One of your usual places</Text>}
      <Text style={{ fontSize: 16, fontWeight: "600", color: colors.text }}>{option.item}</Text>
      <Body muted>{option.area ? `${option.merchant} · ${option.area}` : option.merchant}</Body>
      <View style={{ flexDirection: "row", alignItems: "baseline", gap: 8 }}>
        <Text style={{ fontSize: 20, fontWeight: "700", color: colors.text }}>{formatRupees(option.net_price)}</Text>
        {option.discount_percent > 0 && (
          <Text style={{ color: colors.muted, textDecorationLine: "line-through" }}>{formatRupees(option.price)}</Text>
        )}
        {option.discount_percent > 0 && <Text style={{ color: colors.success, fontWeight: "600" }}>{option.discount_percent}% off</Text>}
      </View>
      {option.reasons.length > 0 && <Body muted>{`Why this? ${option.reasons.join(" · ")}`}</Body>}
      {!option.affordable && <Message tone="error">More than your wallet balance. Add money to order this.</Message>}
      <Button
        title={option.affordable ? `Pay ${formatRupees(option.net_price)}` : "Add money"}
        variant={option.affordable ? "primary" : "secondary"}
        onPress={() =>
          option.affordable
            ? router.push({ pathname: "/pay", params: { kind: "merchant", upi: option.upi_id, amount: rupees } })
            : router.push("/add-money")
        }
      />
    </Card>
  );
}

function Chip({ label, selected, onPress }: { label: string; selected?: boolean; onPress: () => void }) {
  return (
    <Pressable
      onPress={onPress}
      style={{
        borderRadius: 16,
        borderWidth: 1,
        borderColor: selected ? colors.primary : colors.border,
        backgroundColor: selected ? colors.primary : colors.card,
        paddingVertical: 6,
        paddingHorizontal: 12,
      }}
    >
      <Text style={{ color: selected ? colors.primaryText : colors.text }}>{label}</Text>
    </Pressable>
  );
}

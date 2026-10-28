"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";

import { AddressBookModal, RowModal } from "@/components/batches/Modals";
import PartyForm, { fromAddressBook } from "@/components/batches/PartyForm";
import RowsTable, { type RowQuoteView } from "@/components/batches/RowsTable";
import {
  emptyParty,
  emptyRow,
  fromExcel,
  isBlank,
  MAX_ROWS,
  rowRecipient,
  toPackage,
  toParty,
  toQuoteRow,
  validateParty,
  validateRow,
  type PartyErrors,
  type PartyFields,
  type Row,
  type RowErrors,
  type RowField,
} from "@/components/batches/rows";
import ExportXlsxButton from "@/components/ui/ExportXlsxButton";
import { Link, useRouter } from "@/i18n/navigation";
import { intlLocale } from "@/i18n/runtime";
import { listAddresses } from "@/lib/api/address_book";
import { getProfile } from "@/lib/api/auth";
import {
  createBatch,
  parseBatchExcel,
  quoteBatch,
  type BatchMode,
  type BatchQuoteRowResult,
  type BatchShipmentType,
} from "@/lib/api/batches";
import { errorMessage } from "@/lib/api/client";
import type { AddressEntry } from "@/types/address_book";
import type { RateQuoteItem } from "@/types/quote";

/* «Несколько отправлений» — конструктор пакета: отправитель, строки (таблица,
   адресная книга, модалка, Excel), пакетный расчёт, выбор перевозчика, оформление. */

const card: React.CSSProperties = { background: "#fff", border: "1px solid #E2E8EE", borderRadius: 16, padding: "20px 22px", marginBottom: 16 };
const h2: React.CSSProperties = { margin: "0 0 14px", fontSize: 16, fontWeight: 700, color: "#0B2545" };
const toolBtn: React.CSSProperties = {
  padding: "9px 14px", borderRadius: 10, border: "1px solid #CFDCEA", background: "#fff", color: "#0B2545",
  fontSize: 13, fontWeight: 600, cursor: "pointer", fontFamily: "inherit",
};

function money(v: number | string, currency = "KZT") {
  return `${new Intl.NumberFormat(intlLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Number(v))} ${currency === "KZT" ? "₸" : currency}`;
}

const optionKey = (q: RateQuoteItem) => `${q.carrier_code}|${q.tariff_name}`;

function Segmented<T extends string>({ value, options, onChange, label }: { value: T; options: { value: T; label: string }[]; onChange: (v: T) => void; label: string }) {
  return (
    <div role="radiogroup" aria-label={label} style={{ display: "inline-flex", border: "1px solid #E2E8EE", borderRadius: 10, padding: 3, background: "#F8FAFC", flexWrap: "wrap" }}>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          onClick={() => onChange(o.value)}
          style={{ padding: "8px 14px", borderRadius: 8, border: "none", fontSize: 13, fontWeight: 600, fontFamily: "inherit", cursor: "pointer", background: value === o.value ? "#0B2545" : "transparent", color: value === o.value ? "#fff" : "#475569" }}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

export default function NewBatchPage() {
  const t = useTranslations("batches");
  const router = useRouter();

  const [shipmentType, setShipmentType] = useState<BatchShipmentType>("parcel");
  const [mode, setMode] = useState<BatchMode>("different");
  const sameAddress = mode === "same_address";

  const [sender, setSender] = useState<PartyFields>(emptyParty());
  const [senderErrors, setSenderErrors] = useState<PartyErrors>({});
  const [saveSender, setSaveSender] = useState(false);
  const [recipient, setRecipient] = useState<PartyFields>(emptyParty());
  const [recipientErrors, setRecipientErrors] = useState<PartyErrors>({});

  const [rows, setRows] = useState<Row[]>([emptyRow()]);
  const [rowErrors, setRowErrors] = useState<Record<string, RowErrors>>({});
  const [addressBook, setAddressBook] = useState<AddressEntry[]>([]);
  const [modal, setModal] = useState<{ row: Row; isNew: boolean } | null>(null);
  const [abOpen, setAbOpen] = useState(false);

  const [quotes, setQuotes] = useState<Record<string, BatchQuoteRowResult> | null>(null);
  const [quoting, setQuoting] = useState(false);
  const [strategy, setStrategy] = useState<string>("cheapest");
  const [pdConsent, setPdConsent] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [excelBusy, setExcelBusy] = useState(false);
  const excelInput = useRef<HTMLInputElement>(null);

  // Отправитель по умолчанию — из профиля; адресная книга — для выбора.
  useEffect(() => {
    getProfile()
      .then((p) => setSender((s) => ({
        ...s,
        full_name: s.full_name || p.full_name || "",
        phone: s.phone || p.phone || "",
        company_name: s.company_name || p.company_name || "",
        tax_id: s.tax_id || p.tax_id || "",
      })))
      .catch(() => undefined);
    listAddresses().then(setAddressBook).catch(() => setAddressBook([]));
  }, []);

  // Любая правка меняет параметры расчёта — прежние цены больше не верны.
  const invalidate = () => setQuotes(null);

  function updateRow(key: string, field: RowField, value: string) {
    setRows((rs) => rs.map((r) => (r.key === key ? { ...r, [field]: value } : r)));
    setRowErrors((es) => {
      if (!es[key]?.[field]) return es;
      const n = { ...es[key] };
      delete n[field];
      return { ...es, [key]: n };
    });
    invalidate();
  }

  function addRows(newRows: Row[], errors: Record<string, RowErrors> = {}) {
    setRows((rs) => {
      const base = rs.length === 1 && isBlank(rs[0]) ? [] : rs;
      const room = MAX_ROWS - base.length;
      if (newRows.length > room) setError(t("errors.tooManyRows", { max: MAX_ROWS }));
      return [...base, ...newRows.slice(0, Math.max(0, room))];
    });
    setRowErrors((es) => ({ ...es, ...errors }));
    invalidate();
  }

  function removeRow(key: string) {
    setRows((rs) => (rs.length === 1 ? [emptyRow()] : rs.filter((r) => r.key !== key)));
    invalidate();
  }

  async function importExcel(file: File) {
    setExcelBusy(true);
    setError(null);
    try {
      const res = await parseBatchExcel(file);
      const parsed = res.rows.map(fromExcel);
      const errs: Record<string, RowErrors> = {};
      for (const p of parsed) {
        // Ошибки формата с сервера + наши (город из списка, обязательные поля режима).
        errs[p.row.key] = { ...validateRow(p.row, { sameAddress, shipmentType }), ...p.errors };
      }
      addRows(parsed.map((p) => p.row), errs);
    } catch (err) {
      setError(errorMessage(err, t("errors.excel")));
    } finally {
      setExcelBusy(false);
      if (excelInput.current) excelInput.current.value = "";
    }
  }

  function validateAll(): boolean {
    const se = validateParty(sender);
    const re = sameAddress ? validateParty(recipient) : {};
    const rowsErr: Record<string, RowErrors> = {};
    for (const r of rows) {
      const e = validateRow(r, { sameAddress, shipmentType });
      if (Object.keys(e).length) rowsErr[r.key] = e;
    }
    setSenderErrors(se);
    setRecipientErrors(re);
    setRowErrors(rowsErr);
    const ok = !Object.keys(se).length && !Object.keys(re).length && !Object.keys(rowsErr).length;
    if (!ok) {
      setError(t("errors.fixHighlighted"));
      // После отрисовки ошибок (rAF срабатывал раньше, чем React их покажет).
      setTimeout(() => document.querySelector("[aria-invalid='true']")?.scrollIntoView({ block: "center", behavior: "smooth" }), 80);
    }
    return ok;
  }

  async function calculate() {
    setError(null);
    if (!validateAll()) return;
    setQuoting(true);
    try {
      const res = await quoteBatch({
        from_city: sender.city,
        shipment_type: shipmentType,
        rows: rows.map((r) => toQuoteRow(r, sameAddress ? recipient.city : r.recipient_city, shipmentType)),
      });
      const byKey: Record<string, BatchQuoteRowResult> = {};
      res.rows.forEach((q) => { byKey[rows[q.index].key] = q; });
      setQuotes(byKey);
      setStrategy("cheapest");
    } catch (err) {
      setError(errorMessage(err, t("errors.quote")));
    } finally {
      setQuoting(false);
    }
  }

  // Варианты «один перевозчик для всех» — только тарифы, доступные во всех строках.
  const options = useMemo(() => {
    if (!quotes) return [];
    const results = rows.map((r) => quotes[r.key]).filter((q) => q && !q.error && q.quotes.length);
    if (results.length !== rows.length) return [];
    const common = new Map<string, { label: string; total: number }>();
    results[0].quotes.forEach((q) => common.set(optionKey(q), { label: `${q.carrier_name} · ${q.tariff_name}`, total: 0 }));
    for (const r of results) {
      const keys = new Set(r.quotes.map(optionKey));
      for (const k of [...common.keys()]) if (!keys.has(k)) common.delete(k);
    }
    for (const r of results) for (const q of r.quotes) { const o = common.get(optionKey(q)); if (o) o.total += Number(q.price); }
    return [...common.entries()].map(([key, v]) => ({ key, ...v })).sort((a, b) => a.total - b.total);
  }, [quotes, rows]);

  const selected = useMemo(() => {
    const out: Record<string, RateQuoteItem | null> = {};
    if (!quotes) return out;
    for (const r of rows) {
      const q = quotes[r.key];
      if (!q || q.error || !q.quotes.length) { out[r.key] = null; continue; }
      out[r.key] = strategy === "cheapest"
        ? q.quotes.reduce((a, b) => (Number(b.price) < Number(a.price) ? b : a))
        : q.quotes.find((x) => optionKey(x) === strategy) ?? null;
    }
    return out;
  }, [quotes, rows, strategy]);

  const cheapestTotal = rows.reduce((s, r) => s + Number(selected[r.key]?.price ?? 0), 0);
  const total = Object.values(selected).reduce((s, q) => s + Number(q?.price ?? 0), 0);
  const allSelected = !!quotes && rows.every((r) => selected[r.key]);
  // CSE уточняет цену при оформлении (объявленная ценность, тип доставки) —
  // как в обычном оформлении; итог пакета покажем уже по оформленным заказам.
  const hasCse = Object.values(selected).some((q) => q?.carrier_code === "cse");

  const quoteViews: Record<string, RowQuoteView> | null = quotes
    ? Object.fromEntries(rows.map((r) => {
        const q = quotes[r.key];
        const s = selected[r.key];
        if (q?.error) return [r.key, { error: q.error }];
        if (!s) return [r.key, { error: t("noTariffForCarrier") }];
        return [r.key, { label: `${s.carrier_name} · ${s.tariff_name}`, price: money(s.price, s.currency) }];
      }))
    : null;

  async function submit() {
    if (!quotes || !allSelected) return;
    if (!pdConsent) { setError(t("errors.consent")); return; }
    setSubmitting(true);
    setError(null);
    try {
      const batch = await createBatch({
        mode,
        sender: toParty(sender, saveSender),
        pd_consent: true,
        rows: rows.map((r) => {
          const q = quotes[r.key];
          return {
            quote_session_id: q.quote_session_id!,
            public_token: q.public_token!,
            rate_quote_id: selected[r.key]!.id as number,
            recipient: toParty(sameAddress ? recipient : rowRecipient(r)),
            package: toPackage(r, shipmentType),
          };
        }),
      });
      router.push(`/dashboard/batches/${batch.id}`);
    } catch (err) {
      setError(errorMessage(err, t("errors.create")));
      setSubmitting(false);
    }
  }

  return (
    <>
      <div style={{ marginBottom: 16 }}>
        <Link href="/dashboard/batches" style={{ color: "#64748b", fontSize: 14, textDecoration: "none" }}>← {t("backToList")}</Link>
        <h1 style={{ margin: "8px 0 4px", fontSize: 22, fontWeight: 700, color: "#0B2545" }}>{t("newTitle")}</h1>
        <p style={{ margin: 0, fontSize: 14, color: "#64748b" }}>{t("newSubtitle", { max: MAX_ROWS })}</p>
      </div>

      <section style={card}>
        <h2 style={h2}>{t("settings.title")}</h2>
        <div style={{ display: "flex", gap: 24, flexWrap: "wrap" }}>
          <div>
            <div style={{ fontSize: 12, fontWeight: 600, color: "#5F6E7E", marginBottom: 6 }}>{t("settings.what")}</div>
            <Segmented
              label={t("settings.what")}
              value={shipmentType}
              onChange={(v) => { setShipmentType(v); invalidate(); setRowErrors({}); }}
              options={[{ value: "parcel", label: t("settings.parcel") }, { value: "document", label: t("settings.document") }]}
            />
          </div>
          <div>
            <div style={{ fontSize: 12, fontWeight: 600, color: "#5F6E7E", marginBottom: 6 }}>{t("settings.where")}</div>
            <Segmented
              label={t("settings.where")}
              value={mode}
              onChange={(v) => { setMode(v); invalidate(); setRowErrors({}); }}
              options={[{ value: "different", label: t("settings.different") }, { value: "same_address", label: t("settings.same") }]}
            />
          </div>
        </div>
        {sameAddress && <p style={{ margin: "12px 0 0", fontSize: 13, color: "#64748b" }}>{t("settings.sameHint")}</p>}
      </section>

      <section style={card}>
        <h2 style={h2}>{t("sender")}</h2>
        <PartyForm idPrefix="sender" value={sender} onChange={(v) => { setSender(v); setSenderErrors({}); invalidate(); }} errors={senderErrors} addressBook={addressBook} />
        <label style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 12, fontSize: 13, color: "#475569" }}>
          <input type="checkbox" checked={saveSender} onChange={(e) => setSaveSender(e.target.checked)} />
          {t("saveSender")}
        </label>
      </section>

      {sameAddress && (
        <section style={card}>
          <h2 style={h2}>{t("recipient")}</h2>
          <PartyForm idPrefix="recipient" value={recipient} onChange={(v) => { setRecipient(v); setRecipientErrors({}); invalidate(); }} errors={recipientErrors} addressBook={addressBook} />
        </section>
      )}

      <section style={card}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", marginBottom: 12 }}>
          <h2 style={{ ...h2, margin: 0 }}>{t("rowsTitle", { n: rows.length, max: MAX_ROWS })}</h2>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button type="button" style={toolBtn} disabled={rows.length >= MAX_ROWS} onClick={() => setModal({ row: emptyRow(), isNew: true })}>+ {t("addRow")}</button>
            {!sameAddress && <button type="button" style={toolBtn} disabled={rows.length >= MAX_ROWS} onClick={() => setAbOpen(true)}>{t("fromAddressBook")}</button>}
            <ExportXlsxButton endpoint="/batches/template.xlsx" label={t("downloadTemplate")} />
            <button type="button" style={toolBtn} disabled={excelBusy} onClick={() => excelInput.current?.click()}>
              {excelBusy ? t("excelLoading") : t("uploadExcel")}
            </button>
            <input
              ref={excelInput}
              type="file"
              accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
              style={{ display: "none" }}
              onChange={(e) => { const f = e.target.files?.[0]; if (f) void importExcel(f); }}
            />
          </div>
        </div>
        <RowsTable
          rows={rows}
          errors={rowErrors}
          sameAddress={sameAddress}
          shipmentType={shipmentType}
          quotes={quoteViews}
          onChange={updateRow}
          onEdit={(key) => { const row = rows.find((r) => r.key === key); if (row) setModal({ row, isNew: false }); }}
          onRemove={removeRow}
        />
        <button
          type="button"
          style={{ ...toolBtn, marginTop: 10, border: "1px dashed #CFDCEA" }}
          disabled={rows.length >= MAX_ROWS}
          onClick={() => { setRows((rs) => [...rs, emptyRow()]); invalidate(); }}
        >
          + {t("addEmptyRow")}
        </button>
      </section>

      <section style={card}>
        <h2 style={h2}>{t("pricing.title")}</h2>
        {!quotes ? (
          <>
            <p style={{ margin: "0 0 12px", fontSize: 13, color: "#64748b" }}>{t("pricing.hint")}</p>
            <button
              type="button"
              onClick={() => void calculate()}
              disabled={quoting}
              aria-busy={quoting}
              style={{ padding: "12px 24px", borderRadius: 10, border: "none", background: quoting ? "#94A6C0" : "#0B2545", color: "#fff", fontSize: 14, fontWeight: 600, cursor: quoting ? "not-allowed" : "pointer", fontFamily: "inherit" }}
            >
              {quoting ? t("pricing.calculating") : t("pricing.calculate", { n: rows.length })}
            </button>
          </>
        ) : (
          <div role="radiogroup" aria-label={t("pricing.title")} style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {[{ key: "cheapest", label: t("pricing.cheapest"), total: null as number | null }, ...options].map((o) => (
              <label key={o.key} style={{ display: "flex", justifyContent: "space-between", gap: 12, alignItems: "center", padding: "12px 14px", borderRadius: 12, cursor: "pointer", border: `1.5px solid ${strategy === o.key ? "#0B2545" : "#E2E8EE"}`, background: strategy === o.key ? "#F1F5F9" : "#fff" }}>
                <span style={{ display: "flex", gap: 10, alignItems: "center", fontSize: 14, fontWeight: 600, color: "#0B2545" }}>
                  <input type="radio" name="strategy" checked={strategy === o.key} onChange={() => setStrategy(o.key)} />
                  {o.key === "cheapest" ? o.label : t("pricing.oneCarrier", { name: o.label })}
                </span>
                <span style={{ fontSize: 14, fontWeight: 700, color: "#0B2545", whiteSpace: "nowrap" }}>
                  {o.total === null ? (strategy === "cheapest" ? money(cheapestTotal) : "") : money(o.total)}
                </span>
              </label>
            ))}
            {options.length === 0 && <p style={{ margin: 0, fontSize: 13, color: "#64748b" }}>{t("pricing.noCommonCarrier")}</p>}
          </div>
        )}
      </section>

      <section style={{ ...card, position: "sticky", bottom: 12, zIndex: 5, boxShadow: "0 8px 30px rgba(11,37,69,0.10)" }}>
        {error && (
          <div role="alert" style={{ padding: "10px 14px", borderRadius: 10, background: "#FEF2F2", border: "1px solid #FECACA", color: "#B91C1C", fontSize: 13, marginBottom: 12 }}>
            {error}
          </div>
        )}
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 16, flexWrap: "wrap" }}>
          <label style={{ display: "flex", gap: 8, alignItems: "flex-start", fontSize: 13, color: "#475569", maxWidth: 520 }}>
            <input type="checkbox" checked={pdConsent} onChange={(e) => setPdConsent(e.target.checked)} style={{ marginTop: 2 }} />
            {t("consent")}
          </label>
          <div style={{ display: "flex", alignItems: "center", gap: 16, flexWrap: "wrap" }}>
            {quotes && (
              <div>
                <div style={{ fontSize: 12, color: "#64748b" }}>{t("total")}</div>
                <div style={{ fontSize: 22, fontWeight: 800, color: "#0B2545" }}>{money(total)}</div>
                {hasCse && <div style={{ fontSize: 11, color: "#64748b", maxWidth: 220 }}>{t("cseNote")}</div>}
              </div>
            )}
            <button
              type="button"
              onClick={() => void submit()}
              disabled={!allSelected || submitting}
              aria-busy={submitting}
              style={{ padding: "13px 26px", borderRadius: 12, border: "none", background: !allSelected || submitting ? "#94A6C0" : "#0B2545", color: "#fff", fontSize: 15, fontWeight: 600, cursor: !allSelected || submitting ? "not-allowed" : "pointer", fontFamily: "inherit" }}
            >
              {submitting ? t("creating") : t("create", { n: rows.length })}
            </button>
          </div>
        </div>
      </section>

      {modal && (
        <RowModal
          initial={modal.row}
          isNew={modal.isNew}
          sameAddress={sameAddress}
          shipmentType={shipmentType}
          onClose={() => setModal(null)}
          onSave={(row) => {
            if (modal.isNew) addRows([row]);
            else { setRows((rs) => rs.map((r) => (r.key === row.key ? row : r))); setRowErrors((es) => ({ ...es, [row.key]: {} })); invalidate(); }
            setModal(null);
          }}
        />
      )}
      {abOpen && (
        <AddressBookModal
          entries={addressBook}
          onClose={() => setAbOpen(false)}
          onPick={(picked) => {
            addRows(picked.map((a) => {
              const p = fromAddressBook(a);
              return emptyRow({
                recipient_full_name: p.full_name, recipient_phone: p.phone, recipient_tax_id: p.tax_id,
                recipient_company: p.company_name, recipient_email: p.email, recipient_city: p.city,
                recipient_address: p.address_line1,
              });
            }));
            setAbOpen(false);
          }}
        />
      )}
    </>
  );
}

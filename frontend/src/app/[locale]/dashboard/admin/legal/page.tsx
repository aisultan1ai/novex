"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";

import { useIsAdmin } from "@/hooks/use-is-admin";
import {
  listLegalDocuments,
  updateLegalDocument,
  type LegalDocument,
} from "@/lib/api/legal";
import { renderMarkdown } from "@/lib/markdown";

type Lang = "ru" | "kk";

function Preview({ markdown }: { markdown: string }) {
  if (!markdown.trim()) {
    return (
      <div style={{ color: "#94a3b8", fontSize: 13 }}>
        —
      </div>
    );
  }
  return (
    <div
      style={{
        color: "#1E2A38",
        font: "400 14px/1.6 Inter Variable, sans-serif",
        maxHeight: 420,
        overflow: "auto",
      }}
    >
      {renderMarkdown(markdown)}
    </div>
  );
}

function DocEditor({
  doc,
  onSave,
  saving,
  disabled,
  t,
}: {
  doc: LegalDocument;
  onSave: (next: LegalDocument) => Promise<void>;
  saving: boolean;
  disabled: boolean;
  t: ReturnType<typeof useTranslations>;
}) {
  const [lang, setLang] = useState<Lang>("ru");
  const [titleRu, setTitleRu] = useState(doc.title_ru);
  const [titleKk, setTitleKk] = useState(doc.title_kk);
  const [bodyRu, setBodyRu] = useState(doc.body_ru);
  const [bodyKk, setBodyKk] = useState(doc.body_kk);
  const [preview, setPreview] = useState(false);

  // Пересинхронизируем только когда родитель принёс другую версию документа
  // (сохранение из этого же редактора или другой вкладки). Внутренние правки
  // пользователя в textarea сюда не долетают — doc переехал по ссылке только
  // после save.
  useEffect(() => {
    setTitleRu(doc.title_ru);
    setTitleKk(doc.title_kk);
    setBodyRu(doc.body_ru);
    setBodyKk(doc.body_kk);
  }, [doc]);

  const title = lang === "ru" ? titleRu : titleKk;
  const body = lang === "ru" ? bodyRu : bodyKk;
  const setTitle = lang === "ru" ? setTitleRu : setTitleKk;
  const setBody = lang === "ru" ? setBodyRu : setBodyKk;

  async function handleSave() {
    await onSave({
      ...doc,
      title_ru: titleRu,
      title_kk: titleKk,
      body_ru: bodyRu,
      body_kk: bodyKk,
    });
  }

  return (
    <div style={s.card}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 16, marginBottom: 16, flexWrap: "wrap" }}>
        <div>
          <h3 style={s.cardTitle}>{t(`docs.${doc.slug}` as "docs.terms" | "docs.privacy")}</h3>
          <p style={s.hint}>
            {t("updatedAt")}: {doc.updated_at ? new Date(doc.updated_at).toLocaleString() : "—"}
          </p>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <div style={s.tabs}>
            {(["ru", "kk"] as Lang[]).map((l) => (
              <button
                key={l}
                type="button"
                onClick={() => setLang(l)}
                style={{ ...s.tab, ...(lang === l ? s.tabActive : null) }}
              >
                {t(`lang.${l}`)}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={() => setPreview((p) => !p)}
            style={s.previewBtn}
          >
            {preview ? t("hidePreview") : t("showPreview")}
          </button>
        </div>
      </div>

      <label style={s.label}>{t("fieldTitle")}</label>
      <input
        disabled={disabled}
        value={title}
        onChange={(e) => setTitle(e.target.value)}
        style={s.input}
      />

      <label style={{ ...s.label, marginTop: 14 }}>{t("fieldBody")}</label>
      <p style={s.hint}>{t("markdownHint")}</p>
      <div style={{ display: "grid", gridTemplateColumns: preview ? "1fr 1fr" : "1fr", gap: 16 }}>
        <textarea
          disabled={disabled}
          value={body}
          onChange={(e) => setBody(e.target.value)}
          spellCheck={false}
          style={s.textarea}
        />
        {preview && (
          <div style={s.previewPane}>
            <div style={s.previewTitle}>{title || "—"}</div>
            <Preview markdown={body} />
          </div>
        )}
      </div>

      {!disabled && (
        <div style={{ marginTop: 16 }}>
          <button type="button" onClick={handleSave} disabled={saving} style={s.btn}>
            {saving ? t("saving") : t("save")}
          </button>
        </div>
      )}
    </div>
  );
}

export default function AdminLegalPage() {
  const t = useTranslations("admin.legal");
  const isAdmin = useIsAdmin();
  const [docs, setDocs] = useState<LegalDocument[] | null>(null);
  const [savingSlug, setSavingSlug] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ text: string; ok: boolean } | null>(null);

  useEffect(() => {
    listLegalDocuments()
      .then(setDocs)
      .catch(() => setMsg({ text: t("loadFailed"), ok: false }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function handleSave(next: LegalDocument) {
    setSavingSlug(next.slug);
    setMsg(null);
    try {
      const saved = await updateLegalDocument(next.slug, {
        title_ru: next.title_ru,
        title_kk: next.title_kk,
        body_ru: next.body_ru,
        body_kk: next.body_kk,
      });
      setDocs((prev) => prev?.map((d) => (d.slug === saved.slug ? saved : d)) ?? [saved]);
      setMsg({ text: t("saved"), ok: true });
    } catch (e: unknown) {
      setMsg({ text: (e as Error).message, ok: false });
    } finally {
      setSavingSlug(null);
    }
  }

  if (!docs) return <div style={{ color: "#64748b", fontSize: 14 }}>{t("loading")}</div>;

  return (
    <>
      <div style={{ marginBottom: 24 }}>
        <h2 style={{ margin: 0, fontSize: 22, fontWeight: 800, color: "#0B2545" }}>{t("title")}</h2>
        <p style={{ margin: "4px 0 0", fontSize: 14, color: "#64748b" }}>{t("subtitle")}</p>
      </div>

      {msg && (
        <div
          style={{
            padding: "10px 16px",
            borderRadius: 10,
            marginBottom: 20,
            fontSize: 14,
            fontWeight: 500,
            background: msg.ok ? "#f0fdf4" : "#fef2f2",
            border: `1px solid ${msg.ok ? "#bbf7d0" : "#fecaca"}`,
            color: msg.ok ? "#166534" : "#b91c1c",
          }}
        >
          {msg.text}
        </div>
      )}

      <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
        {docs.map((doc) => (
          <DocEditor
            key={doc.slug}
            doc={doc}
            onSave={handleSave}
            saving={savingSlug === doc.slug}
            disabled={!isAdmin}
            t={t}
          />
        ))}
      </div>
    </>
  );
}

const s: Record<string, React.CSSProperties> = {
  card: {
    background: "#ffffff",
    border: "1px solid #E2E8EE",
    borderRadius: 16,
    padding: 24,
  },
  cardTitle: { margin: 0, fontSize: 16, fontWeight: 700, color: "#0B2545" },
  hint: { margin: "4px 0 0", fontSize: 13, color: "#64748b" },
  tabs: {
    display: "inline-flex",
    background: "#F1F5F9",
    borderRadius: 10,
    padding: 3,
    gap: 2,
  },
  tab: {
    padding: "6px 14px",
    borderRadius: 8,
    border: "none",
    background: "transparent",
    color: "#64748b",
    fontSize: 13,
    fontWeight: 600,
    cursor: "pointer",
    fontFamily: "inherit",
  },
  tabActive: { background: "#0B2545", color: "#ffffff" },
  previewBtn: {
    padding: "6px 14px",
    borderRadius: 10,
    border: "1px solid #E2E8EE",
    background: "#ffffff",
    color: "#0B2545",
    fontSize: 13,
    fontWeight: 600,
    cursor: "pointer",
    fontFamily: "inherit",
  },
  label: {
    display: "block",
    fontSize: 12,
    fontWeight: 600,
    color: "#64748b",
    marginBottom: 6,
    textTransform: "uppercase",
    letterSpacing: "0.04em",
  },
  input: {
    width: "100%",
    padding: "10px 12px",
    borderRadius: 10,
    border: "1px solid #E2E8EE",
    fontSize: 14,
    fontFamily: "inherit",
    outline: "none",
    boxSizing: "border-box",
    color: "#0B2545",
  },
  textarea: {
    width: "100%",
    minHeight: 420,
    padding: "12px 14px",
    borderRadius: 10,
    border: "1px solid #E2E8EE",
    fontSize: 13,
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
    lineHeight: 1.55,
    outline: "none",
    boxSizing: "border-box",
    color: "#0B2545",
    resize: "vertical",
  },
  previewPane: {
    padding: "14px 18px",
    border: "1px solid #E2E8EE",
    borderRadius: 10,
    background: "#F7F9FB",
    overflow: "auto",
  },
  previewTitle: {
    font: "700 20px/1.3 'Space Grotesk Variable', 'Inter Variable', sans-serif",
    color: "#0B2545",
    marginBottom: 12,
  },
  btn: {
    padding: "12px 28px",
    borderRadius: 12,
    border: "none",
    background: "#0B2545",
    color: "#ffffff",
    fontSize: 14,
    fontWeight: 700,
    cursor: "pointer",
    fontFamily: "inherit",
  },
};

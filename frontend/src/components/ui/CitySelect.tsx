"use client";

import { useEffect, useRef, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { cityLabel, KZ_CITIES } from "@/lib/cities";

interface CitySelectProps {
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  /** id кнопки — для <label htmlFor> и фокуса на поле с ошибкой. */
  id?: string;
  /** Поле не прошло проверку: красная рамка. */
  invalid?: boolean;
  /** id текста ошибки под полем (aria-describedby). */
  describedBy?: string;
}

export default function CitySelect({ value, onChange, placeholder, id, invalid, describedBy }: CitySelectProps) {
  const t = useTranslations("citySelect");
  const locale = useLocale();
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);

  // Ищем и по русскому, и по казахскому названию: «Караганда» и «Қарағанды».
  const q = search.toLowerCase();
  const filtered = KZ_CITIES.filter(
    (c) => c.label.toLowerCase().includes(q) || cityLabel(c.value, locale).toLowerCase().includes(q),
  );
  const regional = filtered.filter((c) => c.type === "regional");
  const district = filtered.filter((c) => c.type === "district");

  useEffect(() => {
    if (open) {
      setTimeout(() => searchRef.current?.focus(), 10);
    } else {
      setSearch("");
    }
  }, [open]);

  function select(val: string) {
    onChange(val);
    setOpen(false);
  }

  return (
    <div style={{ position: "relative" }}>
      <button
        id={id}
        type="button"
        onClick={() => setOpen((o) => !o)}
        // У кнопки нет aria-invalid - ошибку зачитывает текст из aria-describedby.
        aria-describedby={describedBy}
        style={{
          position: "relative",
          width: "100%",
          border: `1px solid ${open ? "#0B2545" : invalid ? "#DC2626" : "#E2E8EE"}`,
          borderRadius: 12,
          padding: "12px 40px 12px 14px",
          background: open ? "#ffffff" : "#f8fafc",
          fontSize: 15,
          cursor: "pointer",
          outline: "none",
          // Подсказка: #64748B на #f8fafc ≈ 4.6:1 (было #94a3b8 — 2.4:1).
          color: value ? "#0B2545" : "#64748B",
          fontFamily: "inherit",
          textAlign: "left",
          transition: "border-color 0.15s, background 0.15s",
          boxSizing: "border-box",
        }}
      >
        <span style={{ display: "block", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
          {value ? cityLabel(value, locale) : (placeholder ?? t("placeholder"))}
        </span>
        <span
          style={{
            position: "absolute",
            right: 14,
            top: "50%",
            transform: `translateY(-50%) rotate(${open ? "180deg" : "0deg"})`,
            color: "#94a3b8",
            fontSize: 12,
            pointerEvents: "none",
            transition: "transform 0.2s",
            lineHeight: 1,
          }}
        >
          ▾
        </span>
      </button>

      {open && (
        <>
          <div
            style={{
              position: "fixed",
              inset: 0,
              zIndex: 99,
            }}
            onClick={() => setOpen(false)}
          />
          <div
            style={{
              position: "absolute",
              top: "calc(100% + 4px)",
              left: 0,
              right: 0,
              background: "#ffffff",
              border: "1px solid #E2E8EE",
              borderRadius: 12,
              boxShadow: "0 8px 24px rgba(0,0,0,0.10)",
              zIndex: 100,
              maxHeight: 280,
              overflowY: "auto",
            }}
          >
            <input
              ref={searchRef}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder={t("search")}
              style={{
                width: "100%",
                padding: "10px 14px",
                fontSize: 14,
                outline: "none",
                border: "none",
                borderBottom: "1px solid #f1f5f9",
                borderRadius: "12px 12px 0 0",
                boxSizing: "border-box",
                fontFamily: "inherit",
                background: "#ffffff",
              }}
            />

            {filtered.length === 0 ? (
              <div
                style={{
                  padding: 20,
                  textAlign: "center",
                  fontSize: 14,
                  color: "#94a3b8",
                }}
              >
                {t("notFound")}
              </div>
            ) : (
              <>
                {regional.length > 0 && (
                  <>
                    <div style={groupLabelStyle}>{t("regional")}</div>
                    {regional.map((c) => (
                      <CityItem
                        key={c.value}
                        label={cityLabel(c.value, locale)}
                        active={c.value === value}
                        onSelect={() => select(c.value)}
                      />
                    ))}
                  </>
                )}
                {district.length > 0 && (
                  <>
                    <div style={groupLabelStyle}>{t("other")}</div>
                    {district.map((c) => (
                      <CityItem
                        key={c.value}
                        label={cityLabel(c.value, locale)}
                        active={c.value === value}
                        onSelect={() => select(c.value)}
                      />
                    ))}
                  </>
                )}
              </>
            )}
          </div>
        </>
      )}
    </div>
  );
}

const groupLabelStyle: React.CSSProperties = {
  padding: "6px 14px 4px",
  fontSize: 11,
  fontWeight: 700,
  color: "#94a3b8",
  textTransform: "uppercase",
  letterSpacing: "0.05em",
};

function CityItem({
  label,
  active,
  onSelect,
}: {
  label: string;
  active: boolean;
  onSelect: () => void;
}) {
  return (
    <div
      onClick={onSelect}
      style={{
        padding: "10px 14px",
        fontSize: 14,
        color: "#0B2545",
        cursor: "pointer",
        background: active ? "#f1f5f9" : "transparent",
        fontWeight: active ? 600 : 400,
      }}
      onMouseEnter={(e) => {
        if (!active) (e.currentTarget as HTMLDivElement).style.background = "#f8fafc";
      }}
      onMouseLeave={(e) => {
        (e.currentTarget as HTMLDivElement).style.background = active ? "#f1f5f9" : "transparent";
      }}
    >
      {label}
    </div>
  );
}

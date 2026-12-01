"use client";

import { memo, useState } from "react";
import { ChevronDown, ChevronUp, Clock, MapPin, Star } from "lucide-react";
import { useTranslations } from "next-intl";

import { CONTACTS } from "@/lib/config/contacts";
import { SUPPORTED_CARRIERS } from "@/lib/config/landing";

/* Статичные секции главной: «Как это работает», перевозчики, «Почему Novex», FAQ.
   Отдельный memo-компонент без пропсов: ввод в форме расчёта перерисовывает
   HomePage, но не эти секции. Вёрстку телефон/десктоп задаёт CSS
   (globals.css: .home-section, .home-strip, .how-grid, .why-grid, .faq-grid). */

const HOW_IT_WORKS = [
  { step: 1, title: "how.s1.title", desc: "how.s1.desc" },
  { step: 2, title: "how.s2.title", desc: "how.s2.desc" },
  { step: 3, title: "how.s3.title", desc: "how.s3.desc" },
  { step: 4, title: "how.s4.title", desc: "how.s4.desc" },
];

const WHY_NOVEX = [
  {
    icon: <Star size={24} color="#0B2545" />,
    title: "why.prices.title",
    desc: "why.prices.desc",
  },
  {
    icon: <Clock size={24} color="#0B2545" />,
    title: "why.fast.title",
    desc: "why.fast.desc",
  },
  {
    icon: <MapPin size={24} color="#0B2545" />,
    title: "why.tracking.title",
    desc: "why.tracking.desc",
  },
];

const FAQ_ITEMS = [
  { q: "faq.q1.q", a: "faq.q1.a" },
  { q: "faq.q2.q", a: "faq.q2.a" },
  { q: "faq.q3.q", a: "faq.q3.a" },
  { q: "faq.q4.q", a: "faq.q4.a" },
  { q: "faq.q5.q", a: "faq.q5.a" },
  { q: "faq.q6.q", a: "faq.q6.a" },
];

function HomeStaticSections() {
  const t = useTranslations("home");
  const [openFaq, setOpenFaq] = useState<number | null>(0);

  return (
    <>
      {/* How it works */}
      <section className="home-section" style={{ background: "#ffffff" }}>
        <div style={{ maxWidth: 1200, margin: "0 auto" }}>
          <h2
            style={{
              font: "600 32px/1.25 'Space Grotesk Variable', 'Inter Variable', sans-serif",
              color: "#0E1826",
              textAlign: "center",
              margin: "0 0 48px",
            }}
          >
            {t("how.title")}
          </h2>
          <div className="how-grid" style={{ display: "grid", gap: 24 }}>
            {HOW_IT_WORKS.map(({ step, title, desc }) => (
              <div key={step} style={{ textAlign: "center" }}>
                <div
                  style={{
                    width: 48,
                    height: 48,
                    borderRadius: 12,
                    background: "#F1F5F9",
                    color: "#0B2545",
                    font: "700 20px/1 Inter Variable, sans-serif",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    margin: "0 auto 16px",
                  }}
                >
                  {step}
                </div>
                <div style={{ font: "600 18px/1.3 Inter Variable, sans-serif", color: "#0E1826", marginBottom: 8 }}>
                  {t(title)}
                </div>
                <div style={{ font: "400 15px/1.5 Inter Variable, sans-serif", color: "#5F6E7E" }}>
                  {t(desc)}
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* Partners / carriers. Rendered from SUPPORTED_CARRIERS so the strip
          always matches the "N+ служб доставки" claim in the hero - one
          source of truth. */}
      <section className="home-strip" style={{ background: "#FAFAFA", borderTop: "1px solid #E2E8EE", textAlign: "center" }}>
        <p style={{ font: "400 15px/1 Inter Variable, sans-serif", color: "#5F6E7E", margin: "0 0 28px" }}>
          {t("carriersStrip")}
        </p>
        <div style={{ display: "flex", gap: 12, justifyContent: "center", flexWrap: "wrap", alignItems: "center" }}>
          {SUPPORTED_CARRIERS.map((c) => (
            <div
              key={c.code}
              style={{
                background: "#ffffff",
                border: "1px solid #E2E8EE",
                borderRadius: 10,
                padding: "12px 28px",
                font: "700 16px/1 Inter Variable, sans-serif",
                color: "#374151",
                letterSpacing: "0.01em",
              }}
            >
              {c.name}
            </div>
          ))}
        </div>
      </section>

      {/* Why Novex */}
      <section className="home-section" style={{ background: "#FAFAFA", borderTop: "1px solid #E2E8EE" }}>
        <div style={{ maxWidth: 1200, margin: "0 auto" }}>
          <h2
            style={{
              font: "600 32px/1.25 'Space Grotesk Variable', 'Inter Variable', sans-serif",
              color: "#0E1826",
              textAlign: "center",
              margin: "0 0 48px",
            }}
          >
            {t("why.title")}
          </h2>
          <div className="why-grid" style={{ display: "grid", gap: 24 }}>
            {WHY_NOVEX.map(({ icon, title, desc }) => (
              <div
                key={title}
                style={{
                  background: "#ffffff",
                  borderRadius: 16,
                  border: "1px solid #E2E8EE",
                  padding: "28px 24px",
                  boxShadow: "0 1px 3px rgba(0,0,0,0.08)",
                }}
              >
                <div
                  style={{
                    width: 44,
                    height: 44,
                    borderRadius: 10,
                    background: "#F1F5F9",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    marginBottom: 16,
                  }}
                >
                  {icon}
                </div>
                <div style={{ font: "600 20px/1.3 Inter Variable, sans-serif", color: "#0E1826", marginBottom: 8 }}>
                  {t(title)}
                </div>
                <div style={{ font: "400 15px/1.6 Inter Variable, sans-serif", color: "#5F6E7E" }}>
                  {t(desc)}
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* FAQ */}
      <section id="help" className="home-section" style={{ background: "#ffffff" }}>
        <div className="faq-grid" style={{ maxWidth: 1200, margin: "0 auto", display: "grid", gap: 64 }}>
          <div>
            <h2 style={{ font: "600 32px/1.25 'Space Grotesk Variable', 'Inter Variable', sans-serif", color: "#0E1826", margin: "0 0 16px" }}>
              {t("faq.title")}
            </h2>
            <p style={{ font: "400 16px/1.6 Inter Variable, sans-serif", color: "#5F6E7E", margin: "0 0 28px" }}>
              {t("faq.noAnswer")}
            </p>
            <a
              href={`mailto:${CONTACTS.supportEmail}`}
              style={{
                display: "inline-block",
                border: "1.5px solid #E2E8EE",
                background: "#ffffff",
                color: "#0E1826",
                borderRadius: 10,
                padding: "12px 24px",
                font: "600 15px/1 Inter Variable, sans-serif",
                textDecoration: "none",
                transition: "background 0.15s",
              }}
              onMouseEnter={(e) => (e.currentTarget.style.background = "#F9FAFB")}
              onMouseLeave={(e) => (e.currentTarget.style.background = "#ffffff")}
            >
              {t("faq.writeSupport")}
            </a>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 0 }}>
            {FAQ_ITEMS.map((item, i) => {
              const isOpen = openFaq === i;
              return (
                <div
                  key={i}
                  style={{ borderBottom: "1px solid #E2E8EE" }}
                >
                  <button
                    onClick={() => setOpenFaq(isOpen ? null : i)}
                    aria-expanded={isOpen}
                    style={{
                      width: "100%",
                      background: "none",
                      border: "none",
                      padding: "20px 0",
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      cursor: "pointer",
                      font: "500 16px/1.4 Inter Variable, sans-serif",
                      color: "#0E1826",
                      textAlign: "left",
                      gap: 16,
                      fontFamily: "inherit",
                    }}
                  >
                    {t(item.q)}
                    {isOpen
                      ? <ChevronUp size={18} color="#0B2545" style={{ flexShrink: 0 }} />
                      : <ChevronDown size={18} color="#9CA3AF" style={{ flexShrink: 0 }} />
                    }
                  </button>
                  {isOpen && (
                    <div
                      style={{
                        padding: "0 0 20px",
                        font: "400 15px/1.6 Inter Variable, sans-serif",
                        color: "#5F6E7E",
                      }}
                    >
                      {t(item.a)}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </section>
    </>
  );
}

export default memo(HomeStaticSections);

"use client";

import { useEffect, useRef } from "react";

/**
 * Периодический опрос сервера, который не работает в скрытой вкладке.
 *
 * Пока вкладка видна, `tick` вызывается каждые `intervalMs`. Вкладку скрыли —
 * таймер останавливается (никакой нагрузки на сервер от забытых вкладок).
 * Вкладку открыли снова — сразу один вызов, чтобы данные не были устаревшими,
 * и дальше опять по таймеру.
 *
 * `immediate` — вызвать `tick` сразу при включении (первая загрузка).
 * `enabled = false` — опрос выключен (например, ещё нечего ждать или уже дождались).
 * `tick` можно передавать новой функцией на каждый рендер — берётся последняя.
 */
export function useVisiblePolling(
  tick: () => void | Promise<unknown>,
  intervalMs: number,
  { enabled = true, immediate = false }: { enabled?: boolean; immediate?: boolean } = {},
): void {
  const tickRef = useRef(tick);
  useEffect(() => {
    tickRef.current = tick;
  });

  useEffect(() => {
    if (!enabled) return;
    let timer: ReturnType<typeof setInterval> | null = null;
    const run = () => void tickRef.current();
    const start = () => {
      if (timer === null) timer = setInterval(run, intervalMs);
    };
    const stop = () => {
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
    };
    const onVisibilityChange = () => {
      if (document.hidden) {
        stop();
      } else {
        run();
        start();
      }
    };

    if (immediate) run();
    if (!document.hidden) start();
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      stop();
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [intervalMs, enabled, immediate]);
}

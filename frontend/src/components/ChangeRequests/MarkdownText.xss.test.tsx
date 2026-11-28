/**
 * Plan S6.8 — the CR detail markdown must not become an XSS pivot.
 *
 * `impact_summary` and `impact_assessment` are server-generated, but an LLM
 * provider wrote them and a tenant can put arbitrary text into the addendum, so
 * "trusted because server-side" is exactly the assumption that fails. The
 * renderer is `<MarkdownText>`: no `dangerouslySetInnerHTML`, no `rehype-raw`,
 * and `urlTransform` pinned to `react-markdown`'s `defaultUrlTransform`.
 *
 * Assertions are on the *DOM* (what a browser could act on), not on a string
 * match, so they stay true if the renderer is swapped as long as the security
 * property holds.
 */

import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";

import { MarkdownText } from "./MarkdownText";

const IMG_PAYLOAD = '<img src=x onerror="window.__pwned = true">';
const LINK_PAYLOAD = "[click me](javascript:window.__pwned=true)";

describe("MarkdownText — XSS", () => {
  it("never creates an element from an <img onerror> payload", () => {
    const { container } = render(
      <MarkdownText testId="md">{`Before\n\n${IMG_PAYLOAD}\n\nAfter`}</MarkdownText>,
    );

    expect(container.querySelector("img")).toBeNull();
    // No element may carry the inline handler either.
    expect(container.querySelector("[onerror]")).toBeNull();
    expect((window as unknown as { __pwned?: boolean }).__pwned).toBeUndefined();
    expect(screen.getByTestId("md")).toBeInTheDocument();
  });

  it("drops a javascript: URL instead of rendering it as an href", () => {
    const { container } = render(
      <MarkdownText testId="md">{LINK_PAYLOAD}</MarkdownText>,
    );

    const anchors = Array.from(container.querySelectorAll("a"));
    for (const anchor of anchors) {
      expect(anchor.getAttribute("href") ?? "").not.toMatch(/^javascript:/i);
    }
    expect(container.innerHTML).not.toMatch(/javascript:/i);
    expect((window as unknown as { __pwned?: boolean }).__pwned).toBeUndefined();
  });

  it("does not execute a script payload", () => {
    const { container } = render(
      <MarkdownText testId="md">{'<script>window.__pwned = true</script>'}</MarkdownText>,
    );
    expect(container.querySelector("script")).toBeNull();
    expect((window as unknown as { __pwned?: boolean }).__pwned).toBeUndefined();
  });
});

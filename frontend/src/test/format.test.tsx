import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { Prose } from "../components/Prose";
import { ago, duration, percent, plural } from "../format";

test.each([
  [null, "No data"],
  [42, "42 s"],
  [3599, "1 h"],
  [3660, "1 h 1 min"],
  [90_000, "1 d 1 h"],
])("duration(%s) is %s", (input, expected) => expect(duration(input)).toBe(expected));

test("relative time never shows the future", () => {
  expect(ago("2026-01-01T00:00:05Z", Date.parse("2026-01-01T00:00:00Z"))).toBe("just now");
  expect(ago("2026-01-01T00:00:00Z", Date.parse("2026-01-01T02:00:00Z"))).toBe("2 h ago");
});

test("numbers", () => {
  expect(percent(0.954)).toBe("95.4%");
  expect(plural(1, "alert")).toBe("1 alert");
  expect(plural(2, "alert")).toBe("2 alerts");
});

test("runbook text is never treated as HTML", () => {
  const { container } = render(<Prose text={'## Steps\n1. One\n2. <img src=x onerror="x">'} />);
  expect(container.querySelector("img")).toBeNull();
  expect(screen.getAllByRole("listitem")).toHaveLength(2);
  expect(screen.getByRole("heading")).toHaveTextContent("Steps");
});

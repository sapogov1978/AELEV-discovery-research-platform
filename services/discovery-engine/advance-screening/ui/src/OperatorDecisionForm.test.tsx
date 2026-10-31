import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type Keycloak from "keycloak-js";
import { OperatorDecisionForm, reviewItem } from "./OperatorDecisionForm";

const evidence = {owner: "advance-screening", job_id: "review", state: "OPERATOR_REVIEW",
  review_pending: true, attempt: 1, result: {documents: [{request: {document: {text: "Retained source text"}}}]}};

describe("owner operator decisions", () => {
  it("allows only explicitly offered initial input review without a fabricated model response", () => {
    const initial = {owner: "advance-screening", job_id: "initial", state: "PENDING", review_pending: false,
      attempt: 0, result: null, initial_review_request: {document: {text: "Original incoming text"}}};
    expect(reviewItem(initial)).toEqual({job_id: "initial", attempt: 0, text: "Original incoming text"});
    expect(reviewItem({...initial, initial_review_request: null})).toBeUndefined();
    expect(reviewItem({...initial, state: "COMPLETED"})).toBeUndefined();
    expect(reviewItem({...initial, owner: "foreign"})).toBeUndefined();
  });
  it("requires exact owned review evidence, not a processor failure", () => {
    expect(reviewItem(evidence)).toEqual({job_id: "review", attempt: 1, text: "Retained source text"});
    for (const replacement of [{owner: "foreign"}, {review_pending: false}, {state: "CANCELLED"},
      {state: "COMPLETED"}, {attempt: -1}, {result: {}}, {result: null}]) {
      expect(reviewItem({...evidence, ...replacement})).toBeUndefined();
    }
    expect(reviewItem(undefined)).toBeUndefined();
  });
  it("keeps an existing abstention reviewable during priority reassessment", () => {
    expect(reviewItem({...evidence, state: "RUNNING", attempt: 2})?.attempt).toBe(2);
    expect(reviewItem({...evidence, state: "FAILED", review_pending: false})).toBeUndefined();
  });
  it("requires an explicit choice and safely displays original source text", () => {
    const html = renderToStaticMarkup(<OperatorDecisionForm item={{job_id: "review", attempt: 1, text: "<script>bad</script>"}}
      keycloak={{} as Keycloak} ru onApplied={() => {}} />);
    expect(html).toContain("&lt;script&gt;");
    expect(html).not.toContain("<script>");
    expect(html).toContain('type="submit" disabled=""');
    expect(html).toContain("Решение и причина");
    expect(html).toContain("Передать далее — соответствует тематике");
    expect(html).toContain("Отсеять — не соответствует тематике");
    expect(html).toContain("Комментарий (необязательно)");
    expect(html.match(/<button/g)).toHaveLength(1);
  });
  it.each(["SUBJECT_MATCH", "SUBJECT_MISMATCH", "TECHNICAL", "LEGAL"] as const)("submits %s through one unambiguous action button", initialReason => {
    const applied = () => { throw new Error("Rendering must not submit a decision"); };
    const html = renderToStaticMarkup(<OperatorDecisionForm item={{job_id: "review", attempt: 1, text: "Retained text"}}
      initialReason={initialReason} keycloak={{} as Keycloak} ru onApplied={applied} />);
    expect(html).toContain("Решение и причина");
    expect(html).toContain('value="' + initialReason + '" selected=""');
    expect(html).toMatch(new RegExp('<button type="submit"[^>]*>' + (initialReason === "SUBJECT_MATCH" ? "Передать далее" : "Отсеять") + '</button>'));
    expect(html.match(/<button/g)).toHaveLength(1);
    expect(html).toContain("техническая неисправность сайта");
    expect(html).toContain("правовое ограничение");
    expect(html).not.toContain("Подтвердить решение");
  });
});

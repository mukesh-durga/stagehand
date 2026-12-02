import { describe, expect, it } from "vitest";

import { observedResultTemplate } from "./ReceiptsPanel";

describe("observedResultTemplate", () => {
  it("lists the tool's required output fields, filled from the call input where names match", () => {
    const schema = {
      type: "object",
      properties: { notification_id: { type: "string" }, recipient: { type: "string" }, count: { type: "integer" } },
      required: ["notification_id", "recipient", "count"],
    };
    expect(observedResultTemplate(schema, { recipient: "ops@example.com", message: "hi" })).toEqual({
      notification_id: "", recipient: "ops@example.com", count: 0,
    });
  });

  it("is empty when the schema requires nothing or is unknown", () => {
    expect(observedResultTemplate(undefined, { a: 1 })).toEqual({});
    expect(observedResultTemplate({ properties: { a: {} } }, {})).toEqual({});
  });
});

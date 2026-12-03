import { describe, expect, it } from "vitest";

import { EVENT_GROUPS, eventKind } from "./eventStyle";

describe("multimodal trace events", () => {
  it("tag media and routing events instead of falling back to EVENT", () => {
    expect(eventKind("capability_filtered").tag).toBe("CAPS");
    expect(eventKind("resource_switched").tag).toBe("SWITCH");
    for (const t of ["artifact_loaded", "document_processed", "transcription_completed", "artifact_indexed", "retrieval_completed"]) {
      expect(eventKind(t).cls).toBe("kind-media");
    }
  });

  it("filter into the media and models groups", () => {
    expect(EVENT_GROUPS.media("document_processed")).toBe(true);
    expect(EVENT_GROUPS.media("model_called")).toBe(false);
    expect(EVENT_GROUPS.models("resource_switched")).toBe(true);
    expect(EVENT_GROUPS.models("capability_filtered")).toBe(true);
  });
});

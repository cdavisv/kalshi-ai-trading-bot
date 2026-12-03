import { afterEach, describe, expect, it, vi } from "vitest";
import {
  DashboardApiError,
  fetchApi,
  isNextDynamicServerUsageError
} from "./api";

describe("fetchApi", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("throws a typed error with response details for failed API responses", async () => {
    const body = JSON.stringify({ error: "database unavailable" });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(body, {
        status: 503,
        statusText: "Service Unavailable"
      }))
    );

    try {
      await fetchApi("/api/dashboard/overview");
      throw new Error("Expected fetchApi to throw");
    } catch (error) {
      expect(error).toBeInstanceOf(DashboardApiError);
      const apiError = error as DashboardApiError;
      expect(apiError.path).toBe("/api/dashboard/overview");
      expect(apiError.status).toBe(503);
      expect(apiError.statusText).toBe("Service Unavailable");
      expect(apiError.body).toBe(body);
      expect(apiError.message).toContain("503 Service Unavailable");
      expect(apiError.message).toContain(body);
    }
  });

  it("wraps network failures in a typed error", async () => {
    const cause = new TypeError("fetch failed");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw cause;
      })
    );

    try {
      await fetchApi("/api/dashboard/overview");
      throw new Error("Expected fetchApi to throw");
    } catch (error) {
      expect(error).toBeInstanceOf(DashboardApiError);
      const apiError = error as DashboardApiError;
      expect(apiError.path).toBe("/api/dashboard/overview");
      expect(apiError.status).toBeUndefined();
      expect(apiError.cause).toBe(cause);
      expect(apiError.message).toContain("network error");
    }
  });

  it("rethrows Next dynamic rendering signals", async () => {
    const dynamicUsageError = Object.assign(
      new Error("Dynamic server usage"),
      { digest: "DYNAMIC_SERVER_USAGE" }
    );
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw dynamicUsageError;
      })
    );

    await expect(fetchApi("/api/dashboard/overview")).rejects.toBe(
      dynamicUsageError
    );
    expect(isNextDynamicServerUsageError(dynamicUsageError)).toBe(true);
  });

  describe("GET cache policy", () => {
    function stubFetch() {
      const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) =>
        new Response("{}", { status: 200 })
      );
      vi.stubGlobal("fetch", fetchMock);
      return fetchMock;
    }

    it("uses the Next data cache with revalidation on the server", async () => {
      const fetchMock = stubFetch();

      await fetchApi("/api/dashboard/overview");

      expect(fetchMock.mock.calls[0][1]).toMatchObject({
        cache: "force-cache",
        next: { revalidate: 5 }
      });
    });

    it("bypasses the cache for paths that back mutation UIs", async () => {
      const fetchMock = stubFetch();

      for (const path of [
        "/api/quick-flip",
        "/api/portfolio",
        "/api/live-trade/decisions?limit=24"
      ]) {
        await fetchApi(path);
      }

      for (const call of fetchMock.mock.calls) {
        expect(call[1]).toMatchObject({ cache: "no-store" });
        expect(call[1]).not.toHaveProperty("next");
      }
    });

    it("never force-caches in the browser", async () => {
      const fetchMock = stubFetch();
      vi.stubGlobal("window", {});

      await fetchApi("/api/dashboard/overview");

      expect(fetchMock.mock.calls[0][1]).toMatchObject({ cache: "no-store" });
      expect(fetchMock.mock.calls[0][1]).not.toHaveProperty("next");
    });
  });
});

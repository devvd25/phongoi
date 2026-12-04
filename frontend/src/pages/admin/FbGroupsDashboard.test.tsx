import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../../components/Dashboard", () => ({
  DashboardLayout: ({ children, right }: { children: ReactNode; right?: ReactNode }) => (
    <div>
      {right}
      {children}
    </div>
  ),
  Table: ({ head, children }: { head: string[]; children: ReactNode }) => (
    <table>
      <thead>
        <tr>
          {head.map((h) => (
            <th key={h}>{h}</th>
          ))}
        </tr>
      </thead>
      <tbody>{children}</tbody>
    </table>
  ),
}));

import { ToastProvider } from "../../components/ui";
import FbGroupsDashboard from "./FbGroupsDashboard";

function wrap(ui: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <MemoryRouter>
      <QueryClientProvider client={qc}>
        <ToastProvider>{ui}</ToastProvider>
      </QueryClientProvider>
    </MemoryRouter>
  );
}

describe("FbGroupsDashboard API payloads", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("sends object JSON payloads (never double-stringified strings) for sync, check-live, and promote-source", async () => {
    const postBodies: Record<string, unknown> = {};
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === "POST" && init.body) {
        postBodies[url] = JSON.parse(String(init.body));
      }
      if (url.includes("/api/admin/fb-groups/dashboard")) {
        return new Response(
          JSON.stringify({
            summary: {
              total_accounts: 1,
              live_accounts: 1,
              total_system_preset_groups: 38,
              total_discovered_groups: 0,
              total_active_fb_sources: 38,
              total_crawled_posts: 10,
              total_new_posts: 3,
              dedup_by_id: 4,
              dedup_by_content: 2,
              filtered_spam_or_stale: 1,
              max_post_age_days: 30,
              hard_delete_age_days: 31,
            },
            accounts: [
              {
                id: "acc_100032784473305",
                label: "Nick Test",
                c_user: "100032784473305",
                live_status: "live",
                live_message: "LIVE",
                proxy_display: "Direct",
                usage_count: 1,
                enabled: true,
                joined_group_count: 1,
                discovered_sources_count: 1,
                total_posts_crawled: 10,
                total_new: 3,
                total_deduped: 6,
                groups: [
                  {
                    id: 1,
                    account_c_user: "100032784473305",
                    group_id: "999888777",
                    group_name: "Phòng Trọ Đà Nẵng Test",
                    group_url: "https://www.facebook.com/groups/999888777/",
                    group_privacy: "public",
                    is_rental_relevant: true,
                    origin_type: "account_discovered",
                    membership_status: "joined",
                    source_id: null,
                    posts_crawled_total: 10,
                    posts_new_total: 3,
                    posts_dup_id_total: 4,
                    posts_dup_content_total: 2,
                    posts_filtered_total: 1,
                    last_post_id: "fb_post_1",
                    last_new_post_at: null,
                    last_crawled_at: null,
                  },
                ],
              },
            ],
            sources: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/admin/fb-groups/dedup-logs")) {
        return new Response(JSON.stringify({ items: [] }), { status: 200 });
      }
      return new Response(JSON.stringify({ synced_count: 1, rental_count: 1, auto_added_sources: 1, source_id: 103, name: "FB Test" }), {
        status: 200,
      });
    });

    vi.stubGlobal("fetch", fetchMock);
    render(wrap(<FbGroupsDashboard />));

    const syncBtn = await screen.findByText(/Quét DS nhóm từ Nick/i);
    fireEvent.click(syncBtn);

    const checkBtn = screen.getByText(/^Check Live$/i);
    fireEvent.click(checkBtn);

    const promoteBtn = screen.getByText(/Thêm làm nguồn/i);
    fireEvent.click(promoteBtn);

    await waitFor(() => {
      expect(Object.keys(postBodies).length).toBe(3);
    });

    const syncPayload = postBodies["/api/admin/fb-groups/sync-account/acc_100032784473305"];
    expect(typeof syncPayload).toBe("object");
    expect(syncPayload).toEqual({ auto_add_rental_sources: true });

    const checkPayload = postBodies["/api/admin/fb-cookie/check"];
    expect(typeof checkPayload).toBe("object");
    expect(checkPayload).toEqual({ account_id: "acc_100032784473305" });

    const promotePayload = postBodies["/api/admin/fb-groups/promote-source"];
    expect(typeof promotePayload).toBe("object");
    expect(promotePayload).toEqual({
      account_c_user: "100032784473305",
      group_id: "999888777",
      enabled: true,
    });
  });

  it("shows 'Nhập cookie mới' button when an account is DIE and submits replacement cookie", async () => {
    const postBodies: Record<string, unknown> = {};
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (init?.method === "POST" && init.body) {
          postBodies[url] = JSON.parse(String(init.body));
        }
        if (url.includes("/api/admin/fb-groups/dashboard")) {
          return new Response(
            JSON.stringify({
              summary: {
                total_accounts: 1,
                live_accounts: 0,
                total_system_preset_groups: 38,
                total_discovered_groups: 0,
                total_active_fb_sources: 38,
                total_crawled_posts: 369,
                total_new_posts: 54,
                dedup_by_id: 2,
                dedup_by_content: 178,
                filtered_spam_or_stale: 0,
                max_post_age_days: 30,
                hard_delete_age_days: 31,
              },
              accounts: [
                {
                  id: "acc_100032784473305",
                  label: "100032784473305",
                  c_user: "100032784473305",
                  live_status: "checkpoint",
                  live_message: "Phát hiện Checkpoint / Hết hạn khi quét Group",
                  proxy_display: "http://v3:***@proxy:46091",
                  usage_count: 36,
                  enabled: true,
                  joined_group_count: 110,
                  discovered_sources_count: 79,
                  total_posts_crawled: 369,
                  total_new: 54,
                  total_deduped: 180,
                  groups: [],
                },
              ],
              sources: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/admin/fb-groups/dedup-logs")) {
          return new Response(JSON.stringify({ items: [] }), { status: 200 });
        }
        return new Response(JSON.stringify({ total_accounts: 1, live_count: 1 }), { status: 200 });
      }),
    );

    render(wrap(<FbGroupsDashboard />));

    const replaceBtn = await screen.findByText(/Nhập cookie mới/i);
    fireEvent.click(replaceBtn);

    const textarea = await screen.findByPlaceholderText(/Dán nội dung hoặc bấm "Nhập file Cookie/i);
    fireEvent.change(textarea, { target: { value: "c_user=100032784473305; xs=new_xs_token;" } });

    const submitBtn = screen.getByRole("button", { name: /Lưu Cookie & Check Live/i });
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(postBodies["/api/admin/fb-cookie"]).toBeDefined();
    });

    expect(postBodies["/api/admin/fb-cookie"]).toEqual({
      cookie_input: "c_user=100032784473305; xs=new_xs_token;",
      label: "100032784473305",
      proxy_url: "",
      clear_proxy: false,
      check_live: true,
      replace_account_id: "acc_100032784473305",
    });
  });

  it("shows 'LỖI PROXY' badge and lets admin clear/update dead proxy without losing cookies", async () => {
    const postBodies: Record<string, unknown> = {};
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (init?.method === "POST" && init.body) {
          postBodies[url] = JSON.parse(String(init.body));
        }
        if (url.includes("/api/admin/fb-groups/dashboard")) {
          return new Response(
            JSON.stringify({
              summary: {
                total_accounts: 1,
                live_accounts: 0,
                total_system_preset_groups: 38,
                total_discovered_groups: 0,
                total_active_fb_sources: 38,
                total_crawled_posts: 369,
                total_new_posts: 54,
                dedup_by_id: 2,
                dedup_by_content: 178,
                filtered_spam_or_stale: 0,
                max_post_age_days: 30,
                hard_delete_age_days: 31,
              },
              accounts: [
                {
                  id: "acc_100032784473305",
                  label: "100032784473305",
                  c_user: "100032784473305",
                  live_status: "error",
                  live_message: "Lỗi kết nối / Proxy: timed out",
                  proxy_display: "http://v3:***@proxy:46091",
                  usage_count: 36,
                  enabled: true,
                  joined_group_count: 110,
                  discovered_sources_count: 79,
                  total_posts_crawled: 369,
                  total_new: 54,
                  total_deduped: 180,
                  groups: [],
                },
              ],
              sources: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/admin/fb-groups/dedup-logs")) {
          return new Response(JSON.stringify({ items: [] }), { status: 200 });
        }
        return new Response(
          JSON.stringify({
            total_accounts: 1,
            live_count: 1,
            accounts: [{ id: "acc_100032784473305", c_user: "100032784473305", live_status: "live", live_message: "Cookie LIVE" }],
          }),
          { status: 200 },
        );
      }),
    );

    render(wrap(<FbGroupsDashboard />));

    expect(await screen.findByText(/LỖI PROXY/i)).toBeTruthy();
    const proxyBtn = screen.getByText(/^Đổi \/ Bỏ Proxy$/i);
    fireEvent.click(proxyBtn);

    const clearCheckbox = await screen.findByLabelText(/Tắt Proxy/i);
    fireEvent.click(clearCheckbox);

    const saveProxyBtn = screen.getByRole("button", { name: /Lưu Proxy & Check Live/i });
    fireEvent.click(saveProxyBtn);

    await waitFor(() => {
      expect(postBodies["/api/admin/fb-cookie/acc_100032784473305/proxy"]).toBeDefined();
    });

    expect(postBodies["/api/admin/fb-cookie/acc_100032784473305/proxy"]).toEqual({
      proxy_url: "",
      clear_proxy: true,
      check_live: true,
    });
  });
});


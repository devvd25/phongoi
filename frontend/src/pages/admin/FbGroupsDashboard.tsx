import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  ExternalLink,
  Filter,
  FolderPlus,
  Layers,
  Play,
  RefreshCw,
  Search,
  ShieldAlert,
  Sparkles,
  Trash2,
  Upload,
  Users,
} from "lucide-react";
import { useMemo, useRef, useState, type ChangeEvent } from "react";
import { Link } from "react-router-dom";
import { DashboardLayout, Table } from "../../components/Dashboard";
import { Dialog } from "../../components/Dialog";
import { Badge, Button, Card, Checkbox, Chip, Field, Spinner, StatCard, TextArea, useToast } from "../../components/ui";
import { api } from "../../lib/api";
import { num, timeAgo } from "../../lib/format";

type FbAccountGroupItem = {
  id: number;
  account_c_user: string;
  group_id: string;
  group_name: string;
  group_url: string;
  group_privacy: string;
  is_rental_relevant: boolean;
  origin_type: "system_preset" | "account_discovered" | string;
  membership_status: "joined" | "pending_join" | "not_joined" | "unknown" | string;
  source_id: number | null;
  posts_crawled_total: number;
  posts_new_total: number;
  posts_dup_id_total: number;
  posts_dup_content_total: number;
  posts_filtered_total: number;
  last_post_id: string | null;
  last_new_post_at: string | null;
  last_crawled_at: string | null;
};

type FbAccountDetail = {
  id: string;
  label: string;
  c_user: string;
  live_status: string;
  live_message: string;
  proxy_display: string;
  usage_count: number;
  enabled: boolean;
  joined_group_count: number;
  discovered_sources_count: number;
  total_posts_crawled: number;
  total_new: number;
  total_deduped: number;
  groups: FbAccountGroupItem[];
};

type FbSourceMapping = {
  id: number;
  name: string;
  start_url: string;
  group_id: string;
  enabled: boolean;
  status: string;
  origin_type: string;
  last_run_at: string | null;
  total_crawled: number;
  total_new: number;
  joined_accounts: {
    c_user: string;
    label: string;
    membership_status: string;
    posts_crawled_total: number;
    posts_new_total: number;
  }[];
};

type FbGroupsDashboardPayload = {
  summary: {
    total_accounts: number;
    live_accounts: number;
    total_system_preset_groups: number;
    total_discovered_groups: number;
    total_active_fb_sources: number;
    total_crawled_posts: number;
    total_new_posts: number;
    dedup_by_id: number;
    dedup_by_content: number;
    filtered_spam_or_stale: number;
    max_post_age_days: number;
    hard_delete_age_days: number;
  };
  accounts: FbAccountDetail[];
  sources: FbSourceMapping[];
};

type DedupLogItem = {
  id: number;
  fb_post_id: string;
  content_hash: string;
  text_snippet: string;
  group_id: string;
  account_c_user: string;
  listing_id: number | null;
  dedup_result: string;
  hit_count: number;
  posted_at: string | null;
  first_seen_at: string | null;
  last_seen_at: string | null;
};

const MEMBERSHIP_META: Record<string, { label: string; tone: "Success" | "Warning" | "Danger" | "Neutral" }> = {
  joined: { label: "Đã tham gia", tone: "Success" },
  pending_join: { label: "Đang chờ duyệt", tone: "Warning" },
  not_joined: { label: "Chưa tham gia", tone: "Danger" },
  unknown: { label: "Chưa xác minh", tone: "Neutral" },
};

const DEDUP_META: Record<string, { label: string; tone: "Success" | "Info" | "Violet" | "Warning" | "Neutral" }> = {
  new: { label: "Tin mới", tone: "Success" },
  dup_post_id: { label: "Trùng ID bài", tone: "Info" },
  dup_content_hash: { label: "Trùng nội dung", tone: "Violet" },
  dup_semantic: { label: "Trùng ngữ nghĩa", tone: "Warning" },
  filtered: { label: "Bị lọc (cũ/spam)", tone: "Neutral" },
};

export default function FbGroupsDashboard() {
  const toast = useToast();
  const qc = useQueryClient();

  const [selectedAccountId, setSelectedAccountId] = useState<string>("");
  const [autoAddRental, setAutoAddRental] = useState(true);
  const [groupFilter, setGroupFilter] = useState<"all" | "rental" | "discovered">("all");
  const [groupSearch, setGroupSearch] = useState("");
  const [dedupFilter, setDedupFilter] = useState<string>("");
  const [filterLogsByAccount, setFilterLogsByAccount] = useState(false);

  const [replacingAcc, setReplacingAcc] = useState<FbAccountDetail | null>(null);
  const [cookieInput, setCookieInput] = useState("");
  const [cookieLabel, setCookieLabel] = useState("");
  const [cookieProxy, setCookieProxy] = useState("");
  const [clearProxy, setClearProxy] = useState(false);
  const [cookieFileName, setCookieFileName] = useState("");
  const cookieFileRef = useRef<HTMLInputElement>(null);

  const [proxyEditingAcc, setProxyEditingAcc] = useState<FbAccountDetail | null>(null);
  const [proxyInput, setProxyInput] = useState("");
  const [proxyClear, setProxyClear] = useState(false);

  const openReplaceModal = (acc: FbAccountDetail) => {
    setReplacingAcc(acc);
    setCookieLabel(acc.label || acc.c_user || "");
    setCookieProxy("");
    setClearProxy(false);
    setCookieInput("");
    setCookieFileName("");
  };

  const openProxyModal = (acc: FbAccountDetail) => {
    setProxyEditingAcc(acc);
    setProxyInput("");
    setProxyClear(false);
  };

  const handleCookieFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      setCookieInput(text);
      setCookieFileName(file.name);
      if (!cookieLabel.trim()) {
        const stem = file.name.replace(/\.[^.]+$/, "").trim();
        if (stem) setCookieLabel(stem);
      }
      toast(`Đã nạp file "${file.name}". Bấm "Lưu Cookie & Check Live" để thay thế.`, "info");
    } catch {
      toast("Không đọc được file Cookie", "danger");
    } finally {
      e.target.value = "";
    }
  };

  const dashboardQ = useQuery({
    queryKey: ["fb-groups-dashboard"],
    queryFn: () => api<FbGroupsDashboardPayload>("/admin/fb-groups/dashboard"),
    refetchInterval: 20000,
  });

  const accounts = dashboardQ.data?.accounts ?? [];
  const activeAccount = useMemo(
    () => accounts.find((a) => a.id === selectedAccountId) ?? accounts[0] ?? null,
    [accounts, selectedAccountId],
  );

  const logsQ = useQuery({
    queryKey: ["fb-groups-dedup-logs", dedupFilter, filterLogsByAccount ? activeAccount?.c_user ?? "" : ""],
    queryFn: () => {
      const params = new URLSearchParams({ limit: "40" });
      if (dedupFilter) params.set("dedup_result", dedupFilter);
      if (filterLogsByAccount && activeAccount?.c_user) params.set("account_c_user", activeAccount.c_user);
      return api<{ items: DedupLogItem[] }>(`/admin/fb-groups/dedup-logs?${params.toString()}`);
    },
    refetchInterval: 20000,
  });

  const syncMut = useMutation({
    mutationFn: (accountId: string) =>
      api<{ synced_count: number; rental_count: number; auto_added_sources: number }>(
        `/admin/fb-groups/sync-account/${encodeURIComponent(accountId)}`,
        { method: "POST", body: { auto_add_rental_sources: autoAddRental } },
      ),
    onSuccess: (res) => {
      toast(`Đã đồng bộ ${res.synced_count} group từ nick (${res.rental_count} nhóm trọ, thêm mới ${res.auto_added_sources} nguồn).`);
      qc.invalidateQueries({ queryKey: ["fb-groups-dashboard"] });
      qc.invalidateQueries({ queryKey: ["sources"] });
    },
    onError: (e: Error) => toast(e.message || "Không quét được danh sách group từ nick này", "danger"),
  });

  const checkLiveMut = useMutation({
    mutationFn: (accountId?: string) =>
      api("/admin/fb-cookie/check", {
        method: "POST",
        body: accountId ? { account_id: accountId } : {},
      }),
    onSuccess: () => {
      toast("Đã kiểm tra trạng thái LIVE của cookie.");
      qc.invalidateQueries({ queryKey: ["fb-groups-dashboard"] });
    },
    onError: (e: Error) => toast(e.message, "danger"),
  });

  const promoteMut = useMutation({
    mutationFn: (row: FbAccountGroupItem) =>
      api<{ source_id: number; name: string }>("/admin/fb-groups/promote-source", {
        method: "POST",
        body: { account_c_user: row.account_c_user, group_id: row.group_id, enabled: true },
      }),
    onSuccess: (res) => {
      toast(`Đã bật "${res.name}" (#${res.source_id}) vào nguồn thu thập 24/7.`);
      qc.invalidateQueries({ queryKey: ["fb-groups-dashboard"] });
      qc.invalidateQueries({ queryKey: ["sources"] });
    },
    onError: (e: Error) => toast(e.message, "danger"),
  });

  const runSourceMut = useMutation({
    mutationFn: (sourceId: number) => api(`/admin/sources/${sourceId}/run`, { method: "POST" }),
    onSuccess: () => {
      toast("Đã đưa group vào hàng đợi thu thập ngay.");
      qc.invalidateQueries({ queryKey: ["fb-groups-dashboard"] });
    },
    onError: (e: Error) => toast(e.message, "danger"),
  });

  const cleanup31dMut = useMutation({
    mutationFn: () =>
      api<{ archived: number; deleted_listings: number; deleted_crawled_posts: number }>(
        "/admin/fb-groups/cleanup-31d",
        { method: "POST" },
      ),
    onSuccess: (res) => {
      toast(
        `Đã ẩn ${res.archived} tin quá 30 ngày & xóa vĩnh viễn ${res.deleted_listings} tin quá 31 ngày (${res.deleted_crawled_posts} log cũ).`,
      );
      qc.invalidateQueries({ queryKey: ["fb-groups-dashboard"] });
      qc.invalidateQueries({ queryKey: ["fb-groups-dedup-logs"] });
    },
    onError: (e: Error) => toast(e.message, "danger"),
  });

  type CookieActionResp = {
    total_accounts: number;
    live_count: number;
    accounts?: Array<{ id?: string; c_user?: string; live_status?: string; live_message?: string }>;
  };

  const notifyAccountResult = (res: CookieActionResp, targetId?: string, verb = "thay Cookie mới") => {
    const targetAcc =
      res.accounts?.find((a) => (targetId && (a.id === targetId || a.c_user === targetId))) ?? res.accounts?.[0];
    const st = targetAcc?.live_status;
    if (st === "live" || (!targetAcc && res.live_count > 0)) {
      toast(`Đã ${verb} & Check Live thành công (${res.live_count}/${res.total_accounts} nick LIVE).`);
      return;
    }
    if (st === "error") {
      toast(
        `Đã ${verb}, nhưng Proxy đang lỗi/timeout (${targetAcc?.live_message || "timed out"}). Hãy đổi Proxy mới hoặc bật Tắt Proxy.`,
        "danger",
      );
      return;
    }
    toast(
      `Đã ${verb} nhưng Check Live báo chưa hợp lệ (${targetAcc?.live_message || "vui lòng kiểm tra lại"}).`,
      "danger",
    );
  };

  const replaceCookieMut = useMutation({
    mutationFn: () =>
      api<CookieActionResp>("/admin/fb-cookie", {
        method: "POST",
        body: {
          cookie_input: cookieInput,
          label: cookieLabel,
          proxy_url: clearProxy ? "" : cookieProxy,
          clear_proxy: clearProxy,
          check_live: true,
          replace_account_id: replacingAcc?.id ?? null,
        },
      }),
    onSuccess: (res) => {
      notifyAccountResult(res, replacingAcc?.id, "lưu Cookie mới");
      setReplacingAcc(null);
      setCookieInput("");
      setCookieFileName("");
      setClearProxy(false);
      qc.invalidateQueries({ queryKey: ["fb-groups-dashboard"] });
      qc.invalidateQueries({ queryKey: ["fb-cookie"] });
    },
    onError: (e: Error) => toast(e.message || "Không lưu được Cookie mới", "danger"),
  });

  const proxyMut = useMutation({
    mutationFn: () =>
      api<CookieActionResp>(`/admin/fb-cookie/${proxyEditingAcc?.id}/proxy`, {
        method: "POST",
        body: {
          proxy_url: proxyClear ? "" : proxyInput,
          clear_proxy: proxyClear,
          check_live: true,
        },
      }),
    onSuccess: (res) => {
      notifyAccountResult(res, proxyEditingAcc?.id, "cập nhật Proxy");
      setProxyEditingAcc(null);
      setProxyInput("");
      setProxyClear(false);
      qc.invalidateQueries({ queryKey: ["fb-groups-dashboard"] });
      qc.invalidateQueries({ queryKey: ["fb-cookie"] });
    },
    onError: (e: Error) => toast(e.message || "Không cập nhật được Proxy", "danger"),
  });

  const filteredGroups = useMemo(() => {
    const base = activeAccount?.groups ?? [];
    const q = groupSearch.trim().toLowerCase();
    return base.filter((g) => {
      if (groupFilter === "rental" && !g.is_rental_relevant) return false;
      if (groupFilter === "discovered" && g.origin_type !== "account_discovered") return false;
      if (!q) return true;
      return g.group_name.toLowerCase().includes(q) || g.group_id.includes(q);
    });
  }, [activeAccount, groupFilter, groupSearch]);

  const summary = dashboardQ.data?.summary;

  return (
    <DashboardLayout
      role="admin"
      title="Group Facebook theo Cookie"
      sub="Quản lý danh sách nhóm của từng Cookie Facebook, số bài đã cào, lọc trùng 3 tầng & tự xóa tin quá 31 ngày."
      right={
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="secondary"
            icon={<RefreshCw className="h-4 w-4" />}
            onClick={() => dashboardQ.refetch()}
            loading={dashboardQ.isFetching}
          >
            Làm mới
          </Button>
          <Button
            variant="secondary"
            icon={<Trash2 className="h-4 w-4" />}
            loading={cleanup31dMut.isPending}
            onClick={() => cleanup31dMut.mutate()}
          >
            Dọn tin quá {summary?.hard_delete_age_days ?? 31} ngày
          </Button>
          <Button variant="primary" to="/admin/nguon">
            Quản lý Nguồn &amp; Cookie
          </Button>
        </div>
      }
    >
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-violet/25 bg-violet-50/60 px-4 py-2.5 text-xs text-ink-2">
        <span className="flex items-center gap-2 font-semibold text-violet">
          <Sparkles className="h-4 w-4 shrink-0" />
          AI Bot Facebook 24/7 · Quét tin ≤ {summary?.max_post_age_days ?? 30} ngày · Tự xóa hoàn toàn &gt; {summary?.hard_delete_age_days ?? 31} ngày
        </span>
        <span className="text-ink-3">Lọc trùng tự động: ID bài → SHA-256 nội dung → Ngữ nghĩa</span>
      </div>

      {dashboardQ.isLoading ? (
        <Spinner label="Đang tải thống kê Group Facebook theo Cookie…" />
      ) : (
        <div className="space-y-6">
          {/* KPI Summary */}
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
            <StatCard
              label="Cookie Facebook"
              value={`${summary?.live_accounts ?? 0} / ${summary?.total_accounts ?? 0}`}
              delta={(summary?.live_accounts ?? 0) > 0 ? "Đang LIVE sẵn sàng quét" : "Cần gắn/cập nhật Cookie LIVE"}
              tone={(summary?.live_accounts ?? 0) > 0 ? "success" : "warning"}
            />
            <StatCard
              label="Nguồn Group FB"
              value={num((summary?.total_system_preset_groups ?? 0) + (summary?.total_discovered_groups ?? 0))}
              delta={`${summary?.total_system_preset_groups ?? 0} mặc định · +${summary?.total_discovered_groups ?? 0} từ nick`}
              tone="muted"
            />
            <StatCard
              label="Bài đã quét & Tin mới"
              value={num(summary?.total_crawled_posts ?? 0)}
              delta={`${num(summary?.total_new_posts ?? 0)} tin mới hợp lệ`}
              tone="success"
            />
            <StatCard
              label="Tự lọc trùng (ID / Nội dung)"
              value={num((summary?.dedup_by_id ?? 0) + (summary?.dedup_by_content ?? 0))}
              delta={`${num(summary?.dedup_by_id ?? 0)} trùng ID · ${num(summary?.dedup_by_content ?? 0)} trùng ND`}
              tone="muted"
            />
            <StatCard
              label="Chính sách tuổi tin"
              value={`≤ ${summary?.max_post_age_days ?? 30} ngày`}
              delta={`Quá ${summary?.hard_delete_age_days ?? 31} ngày tự xóa DB + ES`}
              tone="warning"
            />
          </div>

          {/* Master-Detail: Cookies List + Groups Owned */}
          <div className="grid gap-6 lg:grid-cols-12">
            {/* Left: Accounts */}
            <Card className="lg:col-span-4 space-y-4">
              <div className="flex items-center justify-between gap-2">
                <h2 className="flex items-center gap-2 text-h3 font-bold">
                  <Users className="h-5 w-5 text-primary" />
                  Tài khoản Cookie ({accounts.length})
                </h2>
                <Button
                  variant="ghost"
                  size="m"
                  loading={checkLiveMut.isPending}
                  onClick={() => checkLiveMut.mutate(undefined)}
                >
                  Check tất cả
                </Button>
              </div>

              <div className="rounded-lg border border-line bg-muted/40 p-3">
                <Checkbox checked={autoAddRental} onChange={setAutoAddRental}>
                  <span className="text-xs leading-snug text-ink-2">
                    Khi quét danh sách nhóm từ nick, tự động thêm nhóm liên quan{" "}
                    <span className="font-semibold text-ink">phòng trọ / căn hộ / cho thuê</span> vào nguồn 24/7.
                  </span>
                </Checkbox>
              </div>

              {accounts.length === 0 ? (
                <div className="rounded-lg border border-dashed border-line p-6 text-center text-sm text-ink-3">
                  Chưa có Cookie Facebook nào trong hệ thống. Vào{" "}
                  <Link to="/admin/nguon" className="font-semibold text-primary underline">
                    Nguồn thu thập
                  </Link>{" "}
                  để nhập file `.json`/`.txt`.
                </div>
              ) : (
                <div className="space-y-3">
                  {accounts.map((acc) => {
                    const selected = activeAccount?.id === acc.id;
                    const isLive = acc.live_status === "live";
                    return (
                      <div
                        key={acc.id}
                        role="button"
                        tabIndex={0}
                        onClick={() => setSelectedAccountId(acc.id)}
                        onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && setSelectedAccountId(acc.id)}
                        className={`cursor-pointer rounded-xl border p-3.5 transition ${
                          selected
                            ? "border-primary bg-primary-50/50 shadow-sm"
                            : "border-line bg-surface hover:border-line-strong"
                        }`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="truncate font-semibold text-ink">{acc.label}</div>
                            <div className="mt-0.5 font-mono text-[11px] text-ink-3">UID: {acc.c_user || "—"}</div>
                          </div>
                          <Badge
                            tone={isLive ? "Success" : acc.live_status === "error" ? "Warning" : "Danger"}
                            dot
                          >
                            {isLive
                              ? "LIVE"
                              : acc.live_status === "error"
                                ? "LỖI PROXY"
                                : acc.live_status === "checkpoint"
                                  ? "CHECKPOINT"
                                  : "DIE"}
                          </Badge>
                        </div>

                        <div className="mt-2.5 grid grid-cols-3 gap-2 rounded-lg bg-muted/60 p-2 text-center text-xs">
                          <div>
                            <div className="font-bold text-ink">{acc.joined_group_count}</div>
                            <div className="text-[11px] text-ink-3">Nhóm</div>
                          </div>
                          <div>
                            <div className="font-bold text-ink">{num(acc.total_posts_crawled)}</div>
                            <div className="text-[11px] text-ink-3">Đã cào</div>
                          </div>
                          <div>
                            <div className="font-bold text-success">{num(acc.total_new)}</div>
                            <div className="text-[11px] text-ink-3">Tin mới</div>
                          </div>
                        </div>

                        <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-ink-3">
                          <span className="truncate">Proxy: {acc.proxy_display}</span>
                          <span>Lọc trùng: {num(acc.total_deduped)}</span>
                        </div>
                        {!isLive && acc.live_message && (
                          <div className="mt-1.5 rounded-md bg-danger-50 px-2.5 py-1 text-[11px] font-medium text-danger">
                            {acc.live_message}
                          </div>
                        )}

                        <div className="mt-3 flex flex-wrap gap-2" onClick={(e) => e.stopPropagation()}>
                          {!isLive && (
                            <Button
                              variant="primary"
                              size="m"
                              className="h-8 px-2.5 text-xs"
                              icon={<Upload className="h-3.5 w-3.5" />}
                              onClick={() => openReplaceModal(acc)}
                            >
                              Nhập cookie mới
                            </Button>
                          )}
                          {acc.live_status === "error" && (
                            <Button
                              variant="secondary"
                              size="m"
                              className="h-8 px-2.5 text-xs"
                              onClick={() => openProxyModal(acc)}
                            >
                              Đổi / Bỏ Proxy
                            </Button>
                          )}
                          <Button
                            variant="secondary"
                            size="m"
                            className="h-8 px-2.5 text-xs"
                            icon={<Search className="h-3.5 w-3.5" />}
                            disabled={!isLive}
                            loading={syncMut.isPending && syncMut.variables === acc.id}
                            onClick={() => syncMut.mutate(acc.id)}
                          >
                            Quét DS nhóm từ Nick
                          </Button>
                          <Button
                            variant="ghost"
                            size="m"
                            className="h-8 px-2.5 text-xs"
                            loading={checkLiveMut.isPending && checkLiveMut.variables === acc.id}
                            onClick={() => checkLiveMut.mutate(acc.id)}
                          >
                            Check Live
                          </Button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </Card>

            {/* Right: Groups for Selected Cookie */}
            <Card className="lg:col-span-8 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h2 className="flex items-center gap-2 text-h3 font-bold">
                    <Layers className="h-5 w-5 text-violet" />
                    {activeAccount ? `Nhóm của "${activeAccount.label}"` : "Danh sách Group Facebook"}
                  </h2>
                  <p className="text-xs text-ink-3">
                    Liệt kê nhóm có sẵn trong hệ thống và nhóm phát hiện từ nick, kèm số bài đã cào và số bài lọc trùng.
                  </p>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <Chip state={groupFilter === "all" ? "selected" : "default"} onClick={() => setGroupFilter("all")}>
                    Tất cả ({activeAccount?.groups.length ?? 0})
                  </Chip>
                  <Chip state={groupFilter === "rental" ? "selected" : "default"} onClick={() => setGroupFilter("rental")}>
                    Nhóm trọ / BĐS
                  </Chip>
                  <Chip state={groupFilter === "discovered" ? "selected" : "default"} onClick={() => setGroupFilter("discovered")}>
                    Bổ sung từ Nick
                  </Chip>
                </div>
              </div>

              <div className="relative">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-3" />
                <input
                  value={groupSearch}
                  onChange={(e) => setGroupSearch(e.target.value)}
                  placeholder="Tìm theo tên nhóm hoặc Group ID…"
                  className="h-10 w-full rounded-md border border-line bg-surface pl-9 pr-3 text-sm text-ink placeholder:text-ink-3 focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/15"
                />
              </div>

              {filteredGroups.length === 0 ? (
                <div className="rounded-xl border border-dashed border-line p-8 text-center text-sm text-ink-3">
                  {activeAccount
                    ? 'Nick này chưa có dữ liệu nhóm. Bấm "Quét DS nhóm từ Nick" ở cột bên trái (khi Cookie đang LIVE) hoặc chạy cào một group để cập nhật thống kê.'
                    : "Chọn một tài khoản Cookie ở cột bên trái để xem chi tiết."}
                </div>
              ) : (
                <Table head={["Nhóm Facebook", "Trạng thái", "Đã cào", "Mới", "Trùng (ID / ND)", "Lần cuối", "Thao tác"]}>
                  {filteredGroups.map((g) => {
                    const mem = MEMBERSHIP_META[g.membership_status] ?? MEMBERSHIP_META.unknown;
                    return (
                      <tr key={g.id} className="hover:bg-muted/30">
                        <td className="max-w-[260px] px-4 py-3">
                          <div className="flex items-center gap-1.5">
                            <span className="truncate font-semibold text-ink" title={g.group_name}>
                              {g.group_name}
                            </span>
                            <a
                              href={g.group_url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="shrink-0 text-ink-3 hover:text-primary"
                              title="Mở group trên Facebook"
                            >
                              <ExternalLink className="h-3.5 w-3.5" />
                            </a>
                          </div>
                          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-ink-3">
                            <span className="font-mono">ID: {g.group_id}</span>
                            <span>·</span>
                            <Badge tone={g.origin_type === "account_discovered" ? "Violet" : "Info"}>
                              {g.origin_type === "account_discovered" ? "Từ Nick" : "Hệ thống"}
                            </Badge>
                            {g.is_rental_relevant && <Badge tone="Accent">Phòng trọ</Badge>}
                          </div>
                        </td>
                        <td className="px-4 py-3">
                          <Badge tone={mem.tone} dot>
                            {mem.label}
                          </Badge>
                        </td>
                        <td className="px-4 py-3 font-semibold">{num(g.posts_crawled_total)}</td>
                        <td className="px-4 py-3 font-semibold text-success">{num(g.posts_new_total)}</td>
                        <td className="px-4 py-3 text-xs">
                          <span className="font-semibold text-primary-700">{num(g.posts_dup_id_total)}</span>
                          {" / "}
                          <span className="font-semibold text-violet">{num(g.posts_dup_content_total)}</span>
                          {g.posts_filtered_total > 0 && (
                            <div className="text-[11px] text-ink-3">Lọc cũ/rác: {num(g.posts_filtered_total)}</div>
                          )}
                        </td>
                        <td className="px-4 py-3 text-xs text-ink-2">
                          <div>{g.last_crawled_at ? timeAgo(g.last_crawled_at) : "Chưa quét"}</div>
                          {g.last_new_post_at && (
                            <div className="text-[11px] text-success">Tin mới: {timeAgo(g.last_new_post_at)}</div>
                          )}
                        </td>
                        <td className="px-4 py-3 text-right">
                          {g.source_id ? (
                            <Button
                              variant="secondary"
                              size="m"
                              className="h-8 px-2.5 text-xs"
                              icon={<Play className="h-3.5 w-3.5" />}
                              loading={runSourceMut.isPending && runSourceMut.variables === g.source_id}
                              onClick={() => g.source_id && runSourceMut.mutate(g.source_id)}
                            >
                              Quét #{g.source_id}
                            </Button>
                          ) : (
                            <Button
                              variant="primary"
                              size="m"
                              className="h-8 px-2.5 text-xs"
                              icon={<FolderPlus className="h-3.5 w-3.5" />}
                              loading={promoteMut.isPending && promoteMut.variables?.id === g.id}
                              onClick={() => promoteMut.mutate(g)}
                            >
                              Thêm làm nguồn
                            </Button>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </Table>
              )}
            </Card>
          </div>

          {/* Deduplication Ledger */}
          <Card className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="flex items-center gap-2 text-h3 font-bold">
                  <Filter className="h-5 w-5 text-primary" />
                  Nhật ký Lọc trùng 3 tầng
                </h2>
                <p className="text-xs text-ink-3">
                  Tầng 1: Khớp ID bài · Tầng 2: Khớp SHA-256 nội dung chuẩn hóa (copy-paste chéo group) · Tầng 3: Độ tương đồng ngữ nghĩa ≥75%.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {activeAccount && (
                  <Checkbox checked={filterLogsByAccount} onChange={setFilterLogsByAccount}>
                    <span className="text-xs text-ink-2">Chỉ xem nick đang chọn</span>
                  </Checkbox>
                )}
                {[
                  ["", "Tất cả"],
                  ["new", "Tin mới"],
                  ["dup_post_id", "Trùng ID"],
                  ["dup_content_hash", "Trùng ND"],
                  ["dup_semantic", "Trùng ngữ nghĩa"],
                ].map(([val, lbl]) => (
                  <Chip key={val || "all"} state={dedupFilter === val ? "selected" : "default"} onClick={() => setDedupFilter(val)}>
                    {lbl}
                  </Chip>
                ))}
              </div>
            </div>

            {logsQ.isLoading ? (
              <Spinner label="Đang tải nhật ký lọc trùng…" />
            ) : (logsQ.data?.items.length ?? 0) === 0 ? (
              <div className="rounded-lg border border-dashed border-line p-6 text-center text-sm text-ink-3">
                Chưa ghi nhận bài Facebook nào khớp bộ lọc hiện tại. Khi Bot chạy quét group, mọi bài mới và bài bị chặn trùng sẽ hiển thị tại đây.
              </div>
            ) : (
              <Table head={["Kết quả", "Post ID & Group", "Trích đoạn nội dung", "Số lần gặp", "Lần thấy cuối", "Tin lưu trữ"]}>
                {(logsQ.data?.items ?? []).map((item) => {
                  const meta = DEDUP_META[item.dedup_result] ?? DEDUP_META.filtered;
                  return (
                    <tr key={item.id}>
                      <td className="px-4 py-3">
                        <Badge tone={meta.tone}>{meta.label}</Badge>
                      </td>
                      <td className="px-4 py-3 text-xs">
                        <div className="font-mono font-semibold text-ink">{item.fb_post_id}</div>
                        <div className="text-ink-3">
                          Group: {item.group_id || "—"} {item.account_c_user ? `· Nick ${item.account_c_user}` : ""}
                        </div>
                      </td>
                      <td className="max-w-md px-4 py-3 text-xs text-ink-2">
                        <p className="line-clamp-2">{item.text_snippet || "—"}</p>
                      </td>
                      <td className="px-4 py-3 font-semibold">{item.hit_count}x</td>
                      <td className="px-4 py-3 text-xs text-ink-3">
                        {item.last_seen_at ? timeAgo(item.last_seen_at) : "—"}
                      </td>
                      <td className="px-4 py-3 text-xs">
                        {item.listing_id ? (
                          <Link to={`/phong/${item.listing_id}`} className="font-semibold text-primary hover:underline">
                            Phòng #{item.listing_id}
                          </Link>
                        ) : (
                          <span className="text-ink-3">—</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </Table>
            )}
          </Card>

          {/* Summary notice */}
          <div className="flex flex-wrap items-center gap-3 rounded-xl border border-line bg-surface px-4 py-3 text-xs text-ink-2">
            {(summary?.live_accounts ?? 0) > 0 ? (
              <CheckCircle2 className="h-4 w-4 shrink-0 text-success" />
            ) : (
              <ShieldAlert className="h-4 w-4 shrink-0 text-warning" />
            )}
            <span>
              Bot chỉ tự động quét bài ≤ 30 ngày, giãn cách từng lượt trên mỗi Cookie (~25–45 bài/lượt, dừng cuộn sớm khi gặp 2 bài đã theo dõi) và không tự spam ấn Tham gia nhóm để bảo vệ nick.
            </span>
          </div>
        </div>
      )}

      <Dialog
        open={Boolean(replacingAcc)}
        onClose={() => setReplacingAcc(null)}
        onSubmit={() => replaceCookieMut.mutate()}
        busy={replaceCookieMut.isPending}
        title={replacingAcc ? `Nhập cookie mới cho "${replacingAcc.label}"` : "Nhập cookie mới"}
        sub={
          replacingAcc
            ? `UID cũ: ${replacingAcc.c_user || "—"} · Proxy hiện tại (${replacingAcc.proxy_display}) sẽ được giữ tự động nếu bạn bỏ trống ô Proxy.`
            : undefined
        }
        submitLabel="Lưu Cookie & Check Live"
      >
        <div className="grid gap-3 sm:grid-cols-2">
          <Field
            label="Tên gợi nhớ tài khoản"
            value={cookieLabel}
            onChange={(e) => setCookieLabel(e.target.value)}
            placeholder="VD: Clone Đà Nẵng 01"
          />
          <Field
            label="Proxy mới (Bỏ trống = giữ Proxy cũ)"
            value={cookieProxy}
            onChange={(e) => {
              setCookieProxy(e.target.value);
              if (e.target.value.trim()) setClearProxy(false);
            }}
            placeholder="http://user:pass@ip:port hoặc bỏ trống"
          />
        </div>

        <Checkbox
          checked={clearProxy}
          onChange={(v) => {
            setClearProxy(v);
            if (v) setCookieProxy("");
          }}
        >
          <span className="text-xs text-ink-2">
            Bỏ Proxy cũ — chạy bằng IP trực tiếp (tick vào đây nếu Proxy cũ bị timeout / hết hạn)
          </span>
        </Checkbox>

        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <input
              ref={cookieFileRef}
              type="file"
              accept=".json,.txt"
              onChange={handleCookieFile}
              className="hidden"
            />
            <Button
              type="button"
              variant="secondary"
              size="m"
              icon={<Upload className="h-4 w-4" />}
              onClick={() => cookieFileRef.current?.click()}
            >
              Nhập file Cookie (.json / .txt)
            </Button>
            {cookieFileName && <Badge tone="Info">{cookieFileName}</Badge>}
          </div>
          <p className="text-[11px] text-ink-3">
            Hỗ trợ file JSON Cookie-Editor, Netscape .txt hoặc dán trực tiếp chuỗi `c_user=...; xs=...` (dù cùng nick cũ hay đổi sang nick mới đều được).
          </p>
        </div>

        <TextArea
          label="Nội dung Cookie Facebook"
          required
          value={cookieInput}
          onChange={(e) => setCookieInput(e.target.value)}
          placeholder={'Dán nội dung hoặc bấm "Nhập file Cookie (.json / .txt)" ở trên...'}
        />
      </Dialog>

      <Dialog
        open={Boolean(proxyEditingAcc)}
        onClose={() => setProxyEditingAcc(null)}
        onSubmit={() => proxyMut.mutate()}
        busy={proxyMut.isPending}
        title={proxyEditingAcc ? `Đổi / Bỏ Proxy cho "${proxyEditingAcc.label}"` : "Cập nhật Proxy"}
        sub={
          proxyEditingAcc
            ? `UID: ${proxyEditingAcc.c_user || "—"} · Giữ nguyên Cookie đã lưu, chỉ cập nhật Proxy mới hoặc chạy IP trực tiếp.`
            : undefined
        }
        submitLabel="Lưu Proxy & Check Live"
      >
        <Field
          label="Proxy mới (http://user:pass@ip:port hoặc ip:port:user:pass)"
          value={proxyInput}
          onChange={(e) => {
            setProxyInput(e.target.value);
            if (e.target.value.trim()) setProxyClear(false);
          }}
          placeholder="http://user:pass@ip:port"
        />
        <Checkbox
          checked={proxyClear}
          onChange={(v) => {
            setProxyClear(v);
            if (v) setProxyInput("");
          }}
        >
          <span className="text-xs font-medium text-ink-2">
            Tắt Proxy (chạy trực tiếp bằng IP máy chủ mà không cần nhập lại Cookie)
          </span>
        </Checkbox>
      </Dialog>
    </DashboardLayout>
  );
}

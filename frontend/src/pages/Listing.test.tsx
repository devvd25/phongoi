import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "../components/ui";
import { AuthProvider } from "../lib/auth";
import { api } from "../lib/api";
import Listing from "./Listing";

vi.mock("../lib/api", async (importOriginal) => {
  const original = await importOriginal<typeof import("../lib/api")>();
  return { ...original, api: vi.fn() };
});

vi.mock("../components/MapView", () => ({
  MapView: () => <div data-testid="mock-map" />,
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  localStorage.clear();
});

function LocationProbe() {
  const loc = useLocation();
  return <div data-testid="current-location">{loc.pathname + loc.search}</div>;
}

function wrap(ui: ReactNode, initialPath = "/phong/101") {
  return (
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[initialPath]}>
        <AuthProvider>
          <ToastProvider>
            <Routes>
              <Route path="/phong/:id" element={ui} />
              <Route path="/dang-nhap" element={<LocationProbe />} />
            </Routes>
          </ToastProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

const baseListing = {
  id: 101,
  title: "Phòng trọ gác lửng Hòa Khánh Bắc",
  description: "Phòng mới sạch đẹp, giờ giấc tự do.",
  price: 2700000,
  area: 24,
  district: "Liên Chiểu",
  street: "Nguyễn Lương Bằng",
  address: "Kiệt Nguyễn Lương Bằng, Liên Chiểu, Đà Nẵng",
  short_address: "Nguyễn Lương Bằng, Liên Chiểu",
  lat: 16.074,
  lng: 108.15,
  image: null,
  images: [],
  room_type: "phong_tro",
  room_type_label: "Phòng trọ",
  amenities: ["gac_lung", "gio_tu_do"],
  amenity_labels: ["Gác lửng", "Giờ tự do"],
  max_people: 2,
  deposit_months: 1,
  risk_level: "low",
  risk_score: 10,
  quality_score: 8.5,
  source_count: 1,
  status: "active",
  posted_at: new Date().toISOString(),
  meta: "24 m² · Gác lửng",
  match: 88,
  reasons: ["Trong ngân sách của bạn"],
  ai_summary: ["Có gác lửng, giờ giấc tự do"],
  price_analysis: {
    p25: 2300000,
    median: 2700000,
    p75: 3200000,
    diff_pct: 0,
    estimate: { low: 2500000, mid: 2700000, high: 2900000, method: "model" },
  },
  monthly_cost: {
    items: [{ label: "Tiền thuê phòng", amount: 2700000 }],
    total: 2700000,
  },
  risk: { level: "low", score: 10, reasons: [], checks: ["Giá phù hợp mặt bằng"] },
  nearby: [],
  sources: [{ name: "Phongtro123", url: "https://phongtro123.com/tin-101", posted_at: new Date().toISOString() }],
  similar: [],
  saved: false,
  personalized: true,
};

const sampleCatalog = {
  amenities: [
    { key: "gac_lung", label: "Gác lửng" },
    { key: "gio_tu_do", label: "Giờ tự do" },
  ],
  districts: ["Liên Chiểu"],
  schools: [],
  room_types: [{ key: "phong_tro", label: "Phòng trọ" }],
  report_reasons: [{ key: "deposit", label: "Đặt cọc" }],
};

describe("Listing contact & Zalo buttons", () => {
  it("shows masked phone for guests and redirects to login with ?next=/phong/101 on click", async () => {
    vi.mocked(api).mockImplementation(async (path: string) => {
      if (path === "/listings/101") {
        return {
          ...baseListing,
          has_phone: true,
          has_zalo: true,
          zalo_status: "confirmed",
          contact_locked: true,
          phone_masked: "0977 112 ***",
          contact_phone: null,
          contact_phone_formatted: null,
          contact_name: "Chị Hoa",
          zalo_url: null,
        };
      }
      if (path === "/catalog") return sampleCatalog;
      return { ok: true };
    });

    render(wrap(<Listing />));

    expect((await screen.findAllByText(/0977 112 \*\*\*/)).length).toBeGreaterThanOrEqual(1);
    const callBtns = screen.getAllByRole("button", { name: /Liên hệ ngay/i });
    expect(callBtns.length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByRole("button", { name: /Nhắn Zalo/i }).length).toBeGreaterThanOrEqual(1);

    fireEvent.click(callBtns[0]);
    expect(await screen.findByTestId("current-location")).toHaveTextContent("/dang-nhap?next=%2Fphong%2F101");
  });

  it("reveals full tel: link and opens zalo.me link for logged-in student while logging contact event", async () => {
    vi.mocked(api).mockImplementation(async (path: string) => {
      if (path === "/listings/101") {
        return {
          ...baseListing,
          has_phone: true,
          has_zalo: true,
          zalo_status: "confirmed",
          contact_locked: false,
          phone_masked: "0977 112 ***",
          contact_phone: "0977112233",
          contact_phone_formatted: "0977 112 233",
          contact_name: "Chị Hoa",
          zalo_url: "https://zalo.me/0977112233",
        };
      }
      if (path === "/catalog") return sampleCatalog;
      return { ok: true };
    });

    render(wrap(<Listing />));

    const zaloLinks = await screen.findAllByRole("link", { name: /Nhắn Zalo/i });
    expect(zaloLinks[0]).toHaveAttribute("href", "https://zalo.me/0977112233");

    const callBtns = screen.getAllByRole("button", { name: /Liên hệ ngay/i });
    fireEvent.click(callBtns[0]);

    await waitFor(() => {
      expect(api).toHaveBeenCalledWith("/listings/101/event", expect.objectContaining({ body: { kind: "contact" } }));
    });
    const telLinks = await screen.findAllByRole("link", { name: /0977 112 233/i });
    expect(telLinks[0]).toHaveAttribute("href", "tel:0977112233");
  });

  it("hides Nhắn Zalo when has_zalo is false (landline) and falls back to Xem bài đăng gốc when no phone exists", async () => {
    let mode: "landline" | "nophone" = "landline";
    vi.mocked(api).mockImplementation(async (path: string) => {
      if (path === "/listings/101") {
        if (mode === "landline") {
          return {
            ...baseListing,
            has_phone: true,
            has_zalo: false,
            zalo_status: "none",
            contact_locked: false,
            phone_masked: "0236 3888 ***",
            contact_phone: "02363888777",
            contact_phone_formatted: "0236 3888 777",
            contact_name: "Ban quản lý KTX",
            zalo_url: null,
          };
        }
        return {
          ...baseListing,
          has_phone: false,
          has_zalo: false,
          zalo_status: "none",
          contact_locked: false,
          phone_masked: null,
          contact_phone: null,
          contact_phone_formatted: null,
          contact_name: null,
          zalo_url: null,
        };
      }
      if (path === "/catalog") return sampleCatalog;
      return { ok: true };
    });

    const { unmount } = render(wrap(<Listing />));
    expect((await screen.findAllByRole("button", { name: /Liên hệ ngay/i })).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText(/Nhắn Zalo/i)).toBeNull();

    unmount();
    mode = "nophone";
    render(wrap(<Listing />));
    expect(await screen.findByRole("link", { name: /Xem bài đăng gốc/i })).toHaveAttribute("href", "https://phongtro123.com/tin-101");
  });
});

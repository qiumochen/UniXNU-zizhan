/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/** @file
  DU-802: Zizhan M4 standalone 5-card UEFI GOP graphical boot menu.

  Uses the shared pure-C geometry & navigation state machine in
  `userland/zizhan-gop-menu-layout.h`, rendering directly over
  EFI_GRAPHICS_OUTPUT_PROTOCOL (both 1080x2520 outer portrait and 2160x1916
  inner landscape) with zero ConOut overlap, Volume Up/Down + Power button
  navigation, countdown progress bar, and deterministic fallbacks.

  Compiles standalone to ARM64 PE/COFF `ZizhanMenu.efi` with clang + lld-link.
**/
#include <Uefi.h>
#include <Protocol/GraphicsOutput.h>
#include <Protocol/LoadedImage.h>
#include <Protocol/SimpleFileSystem.h>
#include <stdint.h>

#include "../../../userland/zizhan-gop-menu-layout.h"

#ifndef SCAN_SUSPEND
#define SCAN_SUSPEND  0x0102
#endif

#define ZGM_TICK_US   (100ULL * 1000ULL)
#define ZGM_PIXEL(r, g, b) { (UINT8)(b), (UINT8)(g), (UINT8)(r), 0 }

static EFI_SYSTEM_TABLE *gST;
static EFI_BOOT_SERVICES *gBS;
static EFI_RUNTIME_SERVICES *gRT;

static EFI_GUID gZgmGopGuid = EFI_GRAPHICS_OUTPUT_PROTOCOL_GUID;

static const EFI_GRAPHICS_OUTPUT_BLT_PIXEL kColBg       = ZGM_PIXEL(0x0B, 0x0D, 0x12);
static const EFI_GRAPHICS_OUTPUT_BLT_PIXEL kColCard     = ZGM_PIXEL(0x16, 0x1A, 0x22);
static const EFI_GRAPHICS_OUTPUT_BLT_PIXEL kColCardSel  = ZGM_PIXEL(0x1F, 0x35, 0x62);
static const EFI_GRAPHICS_OUTPUT_BLT_PIXEL kColBorder   = ZGM_PIXEL(0x2A, 0x31, 0x40);
static const EFI_GRAPHICS_OUTPUT_BLT_PIXEL kColAccent   = ZGM_PIXEL(0x3B, 0x82, 0xF6);
static const EFI_GRAPHICS_OUTPUT_BLT_PIXEL kColText     = ZGM_PIXEL(0xF3, 0xF5, 0xF9);
static const EFI_GRAPHICS_OUTPUT_BLT_PIXEL kColDim      = ZGM_PIXEL(0x8D, 0x96, 0xA5);
static const EFI_GRAPHICS_OUTPUT_BLT_PIXEL kColBadge    = ZGM_PIXEL(0x28, 0x30, 0x3E);
static const EFI_GRAPHICS_OUTPUT_BLT_PIXEL kColBadgeSel = ZGM_PIXEL(0x25, 0x63, 0xEB);
static const EFI_GRAPHICS_OUTPUT_BLT_PIXEL kColBarBg    = ZGM_PIXEL(0x1E, 0x24, 0x30);

typedef struct {
  const char *title;
  const char *subtitle;
  zgm_entry_id_t id;
} zgm_card_spec_t;

static const zgm_card_spec_t kCards[ZGM_DEFAULT_ITEMS] = {
  { "1  ANDROID 14 (STOCK)",     "DEFAULT STOCK BOOT  -  ZERO RESET",     ZGM_ENTRY_ANDROID  },
  { "2  IPADOS 18 (UNIXNU)",     "LOAD KERNEL + TOML FROM UFS ESP",       ZGM_ENTRY_IPADOS   },
  { "3  DIAGNOSTIC / RAMOOPS",   "INSPECT LAST KLOG AND BOOT TELEMETRY",  ZGM_ENTRY_DIAG_LOG },
  { "4  FASTBOOT / BOOTLOADER",  "REBOOT TO ABL FASTBOOT MODE",           ZGM_ENTRY_FASTBOOT },
  { "5  POWER OFF",              "CLEAN SHUTDOWN",                        ZGM_ENTRY_POWEROFF }
};

/* Compact 5x7 uppercase + digit + punctuation bitmap font (row-major, 5 LSBs). */
static void glyph5x7(char c, uint8_t rows[7]) {
  static const uint8_t kBlank[7] = {0, 0, 0, 0, 0, 0, 0};
  const uint8_t *p = kBlank;
  if (c >= 'a' && c <= 'z') {
    c = (char)(c - 'a' + 'A');
  }
  switch (c) {
  case '0': { static const uint8_t g[7] = {0x0E,0x11,0x13,0x15,0x19,0x11,0x0E}; p = g; break; }
  case '1': { static const uint8_t g[7] = {0x04,0x0C,0x04,0x04,0x04,0x04,0x0E}; p = g; break; }
  case '2': { static const uint8_t g[7] = {0x0E,0x11,0x01,0x06,0x08,0x10,0x1F}; p = g; break; }
  case '3': { static const uint8_t g[7] = {0x0E,0x11,0x01,0x06,0x01,0x11,0x0E}; p = g; break; }
  case '4': { static const uint8_t g[7] = {0x02,0x06,0x0A,0x12,0x1F,0x02,0x02}; p = g; break; }
  case '5': { static const uint8_t g[7] = {0x1F,0x10,0x1E,0x01,0x01,0x11,0x0E}; p = g; break; }
  case '6': { static const uint8_t g[7] = {0x06,0x08,0x10,0x1E,0x11,0x11,0x0E}; p = g; break; }
  case '7': { static const uint8_t g[7] = {0x1F,0x01,0x02,0x04,0x08,0x08,0x08}; p = g; break; }
  case '8': { static const uint8_t g[7] = {0x0E,0x11,0x11,0x0E,0x11,0x11,0x0E}; p = g; break; }
  case '9': { static const uint8_t g[7] = {0x0E,0x11,0x11,0x0F,0x01,0x02,0x0C}; p = g; break; }
  case 'A': { static const uint8_t g[7] = {0x0E,0x11,0x11,0x1F,0x11,0x11,0x11}; p = g; break; }
  case 'B': { static const uint8_t g[7] = {0x1E,0x11,0x11,0x1E,0x11,0x11,0x1E}; p = g; break; }
  case 'C': { static const uint8_t g[7] = {0x0E,0x11,0x10,0x10,0x10,0x11,0x0E}; p = g; break; }
  case 'D': { static const uint8_t g[7] = {0x1E,0x11,0x11,0x11,0x11,0x11,0x1E}; p = g; break; }
  case 'E': { static const uint8_t g[7] = {0x1F,0x10,0x10,0x1E,0x10,0x10,0x1F}; p = g; break; }
  case 'F': { static const uint8_t g[7] = {0x1F,0x10,0x10,0x1E,0x10,0x10,0x10}; p = g; break; }
  case 'G': { static const uint8_t g[7] = {0x0E,0x11,0x10,0x17,0x11,0x11,0x0F}; p = g; break; }
  case 'H': { static const uint8_t g[7] = {0x11,0x11,0x11,0x1F,0x11,0x11,0x11}; p = g; break; }
  case 'I': { static const uint8_t g[7] = {0x0E,0x04,0x04,0x04,0x04,0x04,0x0E}; p = g; break; }
  case 'J': { static const uint8_t g[7] = {0x07,0x02,0x02,0x02,0x12,0x12,0x0C}; p = g; break; }
  case 'K': { static const uint8_t g[7] = {0x11,0x12,0x14,0x18,0x14,0x12,0x11}; p = g; break; }
  case 'L': { static const uint8_t g[7] = {0x10,0x10,0x10,0x10,0x10,0x10,0x1F}; p = g; break; }
  case 'M': { static const uint8_t g[7] = {0x11,0x1B,0x15,0x15,0x11,0x11,0x11}; p = g; break; }
  case 'N': { static const uint8_t g[7] = {0x11,0x19,0x15,0x13,0x11,0x11,0x11}; p = g; break; }
  case 'O': { static const uint8_t g[7] = {0x0E,0x11,0x11,0x11,0x11,0x11,0x0E}; p = g; break; }
  case 'P': { static const uint8_t g[7] = {0x1E,0x11,0x11,0x1E,0x10,0x10,0x10}; p = g; break; }
  case 'Q': { static const uint8_t g[7] = {0x0E,0x11,0x11,0x11,0x15,0x12,0x0D}; p = g; break; }
  case 'R': { static const uint8_t g[7] = {0x1E,0x11,0x11,0x1E,0x14,0x12,0x11}; p = g; break; }
  case 'S': { static const uint8_t g[7] = {0x0F,0x10,0x10,0x0E,0x01,0x01,0x1E}; p = g; break; }
  case 'T': { static const uint8_t g[7] = {0x1F,0x04,0x04,0x04,0x04,0x04,0x04}; p = g; break; }
  case 'U': { static const uint8_t g[7] = {0x11,0x11,0x11,0x11,0x11,0x11,0x0E}; p = g; break; }
  case 'V': { static const uint8_t g[7] = {0x11,0x11,0x11,0x11,0x11,0x0A,0x04}; p = g; break; }
  case 'W': { static const uint8_t g[7] = {0x11,0x11,0x11,0x15,0x15,0x1B,0x11}; p = g; break; }
  case 'X': { static const uint8_t g[7] = {0x11,0x11,0x0A,0x04,0x0A,0x11,0x11}; p = g; break; }
  case 'Y': { static const uint8_t g[7] = {0x11,0x11,0x0A,0x04,0x04,0x04,0x04}; p = g; break; }
  case 'Z': { static const uint8_t g[7] = {0x1F,0x01,0x02,0x04,0x08,0x10,0x1F}; p = g; break; }
  case '-': { static const uint8_t g[7] = {0x00,0x00,0x00,0x1F,0x00,0x00,0x00}; p = g; break; }
  case '+': { static const uint8_t g[7] = {0x00,0x04,0x04,0x1F,0x04,0x04,0x00}; p = g; break; }
  case '/': { static const uint8_t g[7] = {0x01,0x02,0x02,0x04,0x08,0x08,0x10}; p = g; break; }
  case '(': { static const uint8_t g[7] = {0x02,0x04,0x08,0x08,0x08,0x04,0x02}; p = g; break; }
  case ')': { static const uint8_t g[7] = {0x08,0x04,0x02,0x02,0x02,0x04,0x08}; p = g; break; }
  case ':': { static const uint8_t g[7] = {0x00,0x04,0x04,0x00,0x04,0x04,0x00}; p = g; break; }
  case '.': { static const uint8_t g[7] = {0x00,0x00,0x00,0x00,0x00,0x04,0x04}; p = g; break; }
  default:  p = kBlank; break;
  }
  for (uint32_t i = 0u; i < 7u; ++i) {
    rows[i] = p[i];
  }
}

static void fillRect(EFI_GRAPHICS_OUTPUT_PROTOCOL *gop, uint32_t x, uint32_t y,
                     uint32_t w, uint32_t h, EFI_GRAPHICS_OUTPUT_BLT_PIXEL col) {
  if (!gop || w == 0u || h == 0u) {
    return;
  }
  gop->Blt(gop, &col, EfiBltVideoFill, 0, 0, x, y, w, h, 0);
}

static void drawBorder(EFI_GRAPHICS_OUTPUT_PROTOCOL *gop, const zgm_rect_t *r,
                       uint32_t t, EFI_GRAPHICS_OUTPUT_BLT_PIXEL col) {
  if (!r || t == 0u) {
    return;
  }
  fillRect(gop, r->x, r->y, r->w, t, col);
  fillRect(gop, r->x, r->y + r->h - t, r->w, t, col);
  fillRect(gop, r->x, r->y, t, r->h, col);
  fillRect(gop, r->x + r->w - t, r->y, t, r->h, col);
}

static void drawString(EFI_GRAPHICS_OUTPUT_PROTOCOL *gop, uint32_t x, uint32_t y,
                       const char *s, uint32_t scale, EFI_GRAPHICS_OUTPUT_BLT_PIXEL fg) {
  if (!gop || !s || scale == 0u) {
    return;
  }
  uint32_t cx = x;
  while (*s != '\0') {
    uint8_t rows[7];
    glyph5x7(*s, rows);
    for (uint32_t r = 0u; r < 7u; ++r) {
      for (uint32_t c = 0u; c < 5u; ++c) {
        if ((rows[r] & (1u << (4u - c))) != 0u) {
          fillRect(gop, cx + c * scale, y + r * scale, scale, scale, fg);
        }
      }
    }
    cx += 6u * scale;
    ++s;
  }
}

static void drawCard(EFI_GRAPHICS_OUTPUT_PROTOCOL *gop, const zgm_layout_t *lay,
                     uint32_t idx, int selected) {
  if (!gop || !lay || idx >= lay->item_count || idx >= ZGM_DEFAULT_ITEMS) {
    return;
  }
  const zgm_rect_t *r = &lay->cards[idx];
  const uint32_t sc = lay->scale;
  fillRect(gop, r->x, r->y, r->w, r->h, selected ? kColCardSel : kColCard);
  drawBorder(gop, r, selected ? 4u : 2u, selected ? kColAccent : kColBorder);

  /* Left accent bar on selected card */
  if (selected) {
    fillRect(gop, r->x + 4u, r->y + 12u, 8u, r->h - 24u, kColAccent);
  }

  /* Number badge */
  const uint32_t badge_s = 28u * sc / 2u;
  const uint32_t bx = r->x + 28u;
  const uint32_t by = r->y + (r->h > badge_s ? (r->h - badge_s) / 2u : 0u);
  fillRect(gop, bx, by, badge_s, badge_s, selected ? kColBadgeSel : kColBadge);

  const uint32_t tx = bx + badge_s + 22u;
  const uint32_t title_sc = sc + 1u;
  const uint32_t sub_sc = (sc > 1u) ? (sc - 1u) : 1u;
  const uint32_t ty = r->y + (r->h / 4u);
  const uint32_t sy = ty + 7u * title_sc + 12u;
  drawString(gop, tx, ty, kCards[idx].title, title_sc, kColText);
  if (sy + 7u * sub_sc < r->y + r->h - 6u) {
    drawString(gop, tx, sy, kCards[idx].subtitle, sub_sc, selected ? kColText : kColDim);
  }
}

static void drawFooter(EFI_GRAPHICS_OUTPUT_PROTOCOL *gop, const zgm_layout_t *lay,
                       const zgm_nav_state_t *nav, uint32_t max_countdown_s) {
  const zgm_rect_t *f = &lay->footer;
  fillRect(gop, f->x, f->y, f->w, f->h, kColBg);

  /* Countdown progress bar */
  const uint32_t bar_h = 10u;
  fillRect(gop, f->x, f->y + 8u, f->w, bar_h, kColBarBg);
  if (!nav->countdown_cancelled && max_countdown_s > 0u && nav->countdown_s > 0u) {
    const uint32_t fill_w = (uint32_t)(((uint64_t)f->w * (uint64_t)nav->countdown_s) / (uint64_t)max_countdown_s);
    if (fill_w > 0u) {
      fillRect(gop, f->x, f->y + 8u, fill_w, bar_h, kColAccent);
    }
  }

  const uint32_t sc = (lay->scale > 1u) ? (lay->scale - 1u) : 1u;
  drawString(gop, f->x, f->y + 32u,
             "VOL UP/DOWN: SELECT   POWER: CONFIRM   1-5: DIRECT", sc, kColDim);
}

static void drawAll(EFI_GRAPHICS_OUTPUT_PROTOCOL *gop, const zgm_layout_t *lay,
                    const zgm_nav_state_t *nav, uint32_t max_countdown_s) {
  fillRect(gop, 0u, 0u, lay->fb_w, lay->fb_h, kColBg);
  const zgm_rect_t *h = &lay->header;
  const uint32_t title_sc = lay->scale + 2u;
  const uint32_t sub_sc = lay->scale;
  drawString(gop, h->x, h->y + 16u, "ZIZHAN M4 DUALBOOT", title_sc, kColText);
  drawString(gop, h->x, h->y + 16u + 7u * title_sc + 14u,
             "MIX FOLD 2  -  ANDROID / IPADOS 18", sub_sc, kColAccent);
  fillRect(gop, h->x, h->y + h->h - 4u, h->w, 2u, kColBorder);

  for (uint32_t i = 0u; i < lay->item_count; ++i) {
    drawCard(gop, lay, i, (i == nav->selected) ? 1 : 0);
  }
  drawFooter(gop, lay, nav, max_countdown_s);
}

static void executeSelection(zgm_entry_id_t choice) {
  if (choice == ZGM_ENTRY_FASTBOOT) {
    static CHAR16 kBootloader[] = L"bootloader";
    gRT->ResetSystem(EfiResetWarm, EFI_SUCCESS, sizeof(kBootloader), kBootloader);
  } else if (choice == ZGM_ENTRY_POWEROFF) {
    gRT->ResetSystem(EfiResetShutdown, EFI_SUCCESS, 0, NULL);
  }
  /* Android / iPadOS / Diag return to caller (UniXNU or BootShim dispatcher) cleanly. */
}

EFI_STATUS
EFIAPI
ZizhanMenuEntry(
  IN EFI_HANDLE        ImageHandle,
  IN EFI_SYSTEM_TABLE  *SystemTable
  )
{
  EFI_GRAPHICS_OUTPUT_PROTOCOL *gop = NULL;
  zgm_layout_t lay;
  zgm_nav_state_t nav;
  EFI_STATUS status;
  const uint32_t kInitialCountdownS = 10u;

  (void)ImageHandle;
  gST = SystemTable;
  gBS = SystemTable->BootServices;
  gRT = SystemTable->RuntimeServices;

  status = gBS->LocateProtocol(&gZgmGopGuid, NULL, (VOID **)&gop);
  if (EFI_ERROR(status) || gop == NULL || gop->Mode == NULL || gop->Mode->Info == NULL) {
    return EFI_UNSUPPORTED;
  }

  const uint32_t fb_w = gop->Mode->Info->HorizontalResolution;
  const uint32_t fb_h = gop->Mode->Info->VerticalResolution;
  if (zgm_compute_layout(fb_w, fb_h, ZGM_DEFAULT_ITEMS, &lay) != 0) {
    return EFI_INVALID_PARAMETER;
  }
  zgm_nav_init(&nav, ZGM_DEFAULT_ITEMS, (uint32_t)ZGM_ENTRY_IPADOS, kInitialCountdownS);
  drawAll(gop, &lay, &nav, kInitialCountdownS);

  EFI_EVENT timer = NULL;
  status = gBS->CreateEvent(EVT_TIMER, TPL_CALLBACK, NULL, NULL, &timer);
  if (EFI_ERROR(status)) {
    return status;
  }
  /* UEFI timer period is in 100 ns ticks: 100 ms = 1,000,000 ticks */
  gBS->SetTimer(timer, TimerPeriodic, 1000000ULL);

  uint32_t tick100ms = 0u;
  while (!nav.confirmed) {
    EFI_EVENT events[2];
    UINTN ev_count = 0u;
    UINTN signaled = 0u;
    events[ev_count++] = timer;
    if (gST->ConIn != NULL) {
      events[ev_count++] = gST->ConIn->WaitForKey;
    }
    status = gBS->WaitForEvent(ev_count, events, &signaled);
    if (EFI_ERROR(status)) {
      break;
    }
    const uint32_t prev = nav.selected;
    if (signaled == 0u) {
      ++tick100ms;
      if (tick100ms >= 10u) {
        tick100ms = 0u;
        zgm_nav_tick_1s(&nav);
        drawFooter(gop, &lay, &nav, kInitialCountdownS);
      }
    } else {
      EFI_INPUT_KEY key;
      if (EFI_ERROR(gST->ConIn->ReadKeyStroke(gST->ConIn, &key))) {
        continue;
      }
      if (key.ScanCode == SCAN_UP || key.UnicodeChar == L'k') {
        zgm_nav_move(&nav, -1);
      } else if (key.ScanCode == SCAN_DOWN || key.UnicodeChar == L'j') {
        zgm_nav_move(&nav, +1);
      } else if (key.UnicodeChar >= L'1' && key.UnicodeChar <= L'5') {
        nav.selected = (uint32_t)(key.UnicodeChar - L'1');
        zgm_nav_confirm(&nav);
      } else if (key.UnicodeChar == CHAR_CARRIAGE_RETURN || key.UnicodeChar == CHAR_LINEFEED ||
                 key.UnicodeChar == L' ' || key.ScanCode == SCAN_SUSPEND || key.ScanCode == SCAN_RIGHT) {
        zgm_nav_confirm(&nav);
      }
      drawFooter(gop, &lay, &nav, kInitialCountdownS);
    }
    if (nav.selected != prev) {
      drawCard(gop, &lay, prev, 0);
      drawCard(gop, &lay, nav.selected, 1);
    }
  }

  gBS->SetTimer(timer, TimerCancel, 0);
  gBS->CloseEvent(timer);
  executeSelection(kCards[nav.selected].id);
  return EFI_SUCCESS;
}

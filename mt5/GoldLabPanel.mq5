//+------------------------------------------------------------------+
//| Gold Lab 보조 패널                                                |
//|                                                                  |
//| 주문 기능 없음. 이 프로그램은 주문·청산·수정 함수를 한 줄도       |
//| 쓰지 않는다(tests/test_goldlab_mt5_panel.py가 검사한다).          |
//| MT5의 "알고 트레이딩"을 꺼 둔 채로 쓴다.                          |
//|                                                                  |
//| 하는 일                                                          |
//|  - 진입선·손절선을 차트에 놓고 "의견 받기"로 계획 점검을 요청    |
//|  - 신호등, 형성 중 패턴의 확인 가격, 최근 패턴, 점검 결과 표시   |
//| 이 컴퓨터의 Gold Lab 처리 프로그램과 공용 폴더                    |
//| (Terminal\Common\Files\goldlab) 파일로만 주고받는다.              |
//+------------------------------------------------------------------+
#property copyright   "Gold Lab"
#property version     "1.11"
#property description "Gold Lab 보조 패널 · 주문 기능 없음"

input int    PanelX     = 12;     // 패널 왼쪽 위치
input int    PanelY     = 0;      // 패널 위쪽 위치 (0 = 원클릭 거래 창 아래에 자동)
input int    PanelWidth = 340;    // 패널 너비
input double DefaultLot = 0.01;   // 랏 기본값
input bool   ShowLevels = true;   // 패턴 확인선·화살표 그리기

#define PFX      "GL_"
#define DIR      "goldlab\\"
#define FONT     "Malgun Gothic"
#define FONT_B   "Malgun Gothic Bold"
#define MAXROWS  48

// colours
#define C_INK    C'28,28,36'
#define C_BODY   C'45,45,55'
#define C_SUB    C'105,105,118'
#define C_FAINT  C'150,150,160'
#define C_LONG   C'214,48,49'
#define C_SHORT  C'37,99,235'

string g_side    = "long";
bool   g_folded  = false;
string g_updated = "";
int    g_rows    = 0;
double g_s       = 1.0;      // screen scale: object sizes are pixels, fonts follow Windows scaling
int    g_x = 0, g_y = 0, g_w = 0;
int    g_planY = 0, g_dynY = 0, g_goY = 0;
bool   g_busy = false;        // a request from this chart is queued or being answered
uint   g_sentAt = 0;          // GetTickCount of the last send: one click, one request
string g_local = "";         // a message from this panel (sent / failed), shown until the worker answers
color  g_localClr = C_SUB;
datetime g_localUntil = 0;
bool   g_drag = false, g_wasDown = false, g_moved = false;   // the title bar drags the panel
int    g_dx = 0, g_dy = 0;
long   g_scroll = 1;

int S(const int v) { return((int)MathRound(v * g_s)); }

//+------------------------------------------------------------------+
int OnInit()
  {
   g_s = MathMax(1.0, TerminalInfoInteger(TERMINAL_SCREEN_DPI) / 96.0);
   ChartSetInteger(0, CHART_EVENT_MOUSE_MOVE, true);
   WriteChartInfo();
   Layout();
   ReadPanel();
   EventSetTimer(2);
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   ObjectsDeleteAll(0, PFX);
   ChartRedraw();
  }

void OnTick() { }

void OnTimer()
  {
   static int n = 0;
   if(++n % 30 == 0)
      WriteChartInfo();          // keep-alive: the bridge drops charts silent for five minutes
   LineTags();                   // a new bar: the tags follow the newest candle
   ReadPanel();
  }

//+------------------------------------------------------------------+
//| where the panel sits: below MT5's one-click trading box when it is on |
//+------------------------------------------------------------------+
int AutoY() { return(PanelY > 0 ? S(PanelY) : S(28) + (ChartGetInteger(0, CHART_SHOW_ONE_CLICK) ? S(80) : 0)); }
string KeyX() { return("GLpanel_x_" + IntegerToString(ChartID())); }
string KeyY() { return("GLpanel_y_" + IntegerToString(ChartID())); }

void Layout()
  {
   g_w = S(MathMax(280, PanelWidth));
   g_moved = GlobalVariableCheck(KeyX()) && GlobalVariableCheck(KeyY());   // where the user last dragged it on this chart
   g_x = g_moved ? (int)GlobalVariableGet(KeyX()) : S(PanelX);
   g_y = g_moved ? (int)GlobalVariableGet(KeyY()) : AutoY();
   Clamp(g_x, g_y);
   BuildPanel();
  }

void Clamp(int &x, int &y)
  {
   int cw = (int)ChartGetInteger(0, CHART_WIDTH_IN_PIXELS), ch = (int)ChartGetInteger(0, CHART_HEIGHT_IN_PIXELS);
   if(cw > 0) x = MathMax(0, MathMin(x, cw - S(80)));
   if(ch > 0) y = MathMax(0, MathMin(y, ch - S(36)));
  }

bool IsPanelObject(const string n)
  {
   if(StringFind(n, PFX) != 0) return(false);
   long t = ObjectGetInteger(0, n, OBJPROP_TYPE);
   return(t == OBJ_LABEL || t == OBJ_BUTTON || t == OBJ_EDIT || t == OBJ_RECTANGLE_LABEL);
  }

// while dragging, slide what is there instead of rebuilding it
void ShiftPanel(const int dx, const int dy)
  {
   for(int i = ObjectsTotal(0, 0, -1) - 1; i >= 0; i--)
     {
      string n = ObjectName(0, i, 0, -1);
      if(!IsPanelObject(n)) continue;
      ObjectSetInteger(0, n, OBJPROP_XDISTANCE, ObjectGetInteger(0, n, OBJPROP_XDISTANCE) + dx);
      ObjectSetInteger(0, n, OBJPROP_YDISTANCE, ObjectGetInteger(0, n, OBJPROP_YDISTANCE) + dy);
     }
   g_planY += dy; g_dynY += dy; g_goY += dy;
  }

// folded: only the title bar shows; the rest is hidden, not deleted, so the lot and reason stay
void ApplyFold()
  {
   for(int i = ObjectsTotal(0, 0, -1) - 1; i >= 0; i--)
     {
      string n = ObjectName(0, i, 0, -1);
      if(!IsPanelObject(n) || n == PFX + "bg" || n == PFX + "title" || n == PFX + "fold") continue;
      ObjectSetInteger(0, n, OBJPROP_TIMEFRAMES, g_folded ? OBJ_NO_PERIODS : OBJ_ALL_PERIODS);
     }
  }

//+------------------------------------------------------------------+
//| text measuring: wrap by the real pixel width, not by characters  |
//+------------------------------------------------------------------+
int TextW(const string s, const int size, const string font)
  {
   uint w = 0, h = 0;
   TextSetFont(font, -size * 10);           // tenths of a point: follows Windows scaling like the labels do
   TextGetSize(s, w, h);
   return((int)w);
  }

int TextH(const int size, const string font)
  {
   uint w = 0, h = 0;
   TextSetFont(font, -size * 10);
   TextGetSize("가Ag", w, h);
   return((int)h);
  }

int Wrap(const string text, const int maxw, const int size, const string font, string &out[])
  {
   ArrayResize(out, 0);
   string words[];
   int nw = StringSplit(text, ' ', words);
   string line = "";
   for(int i = 0; i < nw; i++)
     {
      string word = words[i];
      if(word == "") continue;
      string cand = line == "" ? word : line + " " + word;
      if(TextW(cand, size, font) <= maxw) { line = cand; continue; }
      if(line != "") { int n = ArraySize(out); ArrayResize(out, n + 1); out[n] = line; line = ""; }
      // a word wider than the line: cut it by characters
      while(TextW(word, size, font) > maxw && StringLen(word) > 1)
        {
         int take = StringLen(word) - 1;
         while(take > 1 && TextW(StringSubstr(word, 0, take), size, font) > maxw) take--;
         int n = ArraySize(out); ArrayResize(out, n + 1); out[n] = StringSubstr(word, 0, take);
         word = StringSubstr(word, take);
        }
      line = word;
     }
   if(line != "") { int n = ArraySize(out); ArrayResize(out, n + 1); out[n] = line; }
   return(ArraySize(out));
  }

string Fit(const string text, const int maxw, const int size, const string font)
  {
   if(TextW(text, size, font) <= maxw) return(text);
   string t = text;
   while(StringLen(t) > 1 && TextW(t + "…", size, font) > maxw) t = StringSubstr(t, 0, StringLen(t) - 1);
   return(t + "…");
  }

//+------------------------------------------------------------------+
//| small drawing helpers                                            |
//+------------------------------------------------------------------+
void Label(const string name, int x, int y, const string text, color clr, int size = 9, string font = FONT)
  {
   if(ObjectFind(0, name) < 0)
     {
      ObjectCreate(0, name, OBJ_LABEL, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
      ObjectSetInteger(0, name, OBJPROP_ZORDER, 10);
     }
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetString(0, name, OBJPROP_TEXT, text == "" ? " " : text);
   ObjectSetString(0, name, OBJPROP_FONT, font);
   ObjectSetInteger(0, name, OBJPROP_FONTSIZE, size);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
  }

void Button(const string name, int x, int y, int w, int h, const string text, color bg, color fg = clrWhite, int size = 9)
  {
   if(ObjectFind(0, name) < 0)
     {
      ObjectCreate(0, name, OBJ_BUTTON, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
      ObjectSetInteger(0, name, OBJPROP_ZORDER, 11);
      ObjectSetString(0, name, OBJPROP_FONT, FONT);
     }
   ObjectSetInteger(0, name, OBJPROP_FONTSIZE, size);
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_XSIZE, w);
   ObjectSetInteger(0, name, OBJPROP_YSIZE, h);
   ObjectSetString(0, name, OBJPROP_TEXT, text);
   ObjectSetInteger(0, name, OBJPROP_BGCOLOR, bg);
   ObjectSetInteger(0, name, OBJPROP_COLOR, fg);
   ObjectSetInteger(0, name, OBJPROP_BORDER_COLOR, bg);
   ObjectSetInteger(0, name, OBJPROP_STATE, false);
  }

void Edit(const string name, int x, int y, int w, int h, const string text)
  {
   if(ObjectFind(0, name) < 0)
     {
      ObjectCreate(0, name, OBJ_EDIT, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
      ObjectSetInteger(0, name, OBJPROP_ZORDER, 11);
      ObjectSetString(0, name, OBJPROP_FONT, FONT);
      ObjectSetInteger(0, name, OBJPROP_FONTSIZE, 9);
      ObjectSetInteger(0, name, OBJPROP_COLOR, clrBlack);
      ObjectSetInteger(0, name, OBJPROP_BGCOLOR, clrWhite);
      ObjectSetInteger(0, name, OBJPROP_BORDER_COLOR, C'180,180,190');
      ObjectSetString(0, name, OBJPROP_TEXT, text);
     }
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_XSIZE, w);
   ObjectSetInteger(0, name, OBJPROP_YSIZE, h);
  }

void Rect(const string name, int x, int y, int w, int h, color bg, color border)
  {
   if(ObjectFind(0, name) < 0)
     {
      ObjectCreate(0, name, OBJ_RECTANGLE_LABEL, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
      ObjectSetInteger(0, name, OBJPROP_ZORDER, 9);
      ObjectSetInteger(0, name, OBJPROP_BORDER_TYPE, BORDER_FLAT);
     }
   ObjectSetInteger(0, name, OBJPROP_BGCOLOR, bg);
   ObjectSetInteger(0, name, OBJPROP_COLOR, border);
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_XSIZE, w);
   ObjectSetInteger(0, name, OBJPROP_YSIZE, MathMax(1, h));
  }

color LightColour(const string level)
  {
   if(level == "red")   return(clrRed);
   if(level == "amber") return(clrDarkOrange);
   return(clrDimGray);                   // grey is "no rule hit", never a safe state
  }

string Px(double v) { return(v > 0 ? DoubleToString(v, _Digits) : "-"); }

//+------------------------------------------------------------------+
//| the panel: fixed controls on top, everything that varies below   |
//+------------------------------------------------------------------+
void BuildPanel()
  {
   // the background first: MT5 draws objects in the order they were made,
   // so anything made before it would be hidden under it
   Rect(PFX + "bg", g_x, g_y, g_w, S(200), C'250,250,252', C'200,200,212');
   int x = g_x + S(10), y = g_y + S(8);
   Label(PFX + "title", x, y, "Gold Lab 계획 점검 · 주문 기능 없음", C_INK, 10, FONT_B);
   ObjectSetString(0, PFX + "title", OBJPROP_TOOLTIP, "제목 줄을 끌어서 패널을 옮길 수 있습니다");
   Button(PFX + "fold", g_x + g_w - S(56), y - S(1), S(46), S(22), g_folded ? "펼치기" : "접기", C'130,130,145', clrWhite, 8);
   y += S(30);
   Button(PFX + "long",  x,          y, S(52), S(26), "롱", g_side == "long"  ? C_LONG  : C'205,205,212', g_side == "long"  ? clrWhite : C'60,60,60');
   Button(PFX + "short", x + S(56),  y, S(52), S(26), "숏", g_side == "short" ? C_SHORT : C'205,205,212', g_side == "short" ? clrWhite : C'60,60,60');
   Button(PFX + "lines", x + S(116), y, S(116), S(26), "진입·손절선 놓기", C'90,90,105');
   Label(PFX + "lotl", x + S(242), y + S(4), "랏", C_SUB);
   Edit(PFX + "lots", x + S(260), y + S(2), g_w - S(280), S(22), DoubleToString(DefaultLot, 2));
   y += S(34);
   Label(PFX + "notel", x, y + S(3), "이유", C_SUB);
   Edit(PFX + "note", x + S(34), y, g_w - S(54), S(24), "");
   y += S(32);
   g_planY = y;
   y += S(40);
   g_goY = y;
   GoButton();
   y += S(40);
   Rect(PFX + "sep", g_x + S(10), y, g_w - S(20), 1, C'215,215,225', C'215,215,225');
   g_dynY = y + S(8);
   UpdatePlanText();
   ChartRedraw();
  }

void GoButton()
  {
   bool wait = g_busy || (g_sentAt > 0 && GetTickCount() - g_sentAt < 15000);
   Button(PFX + "go", g_x + S(10), g_goY, g_w - S(20), S(30), wait ? "결과 기다리는 중 · 2~6분" : "의견 받기",
          wait ? C'150,150,162' : C'17,24,39', clrWhite, 10);
  }

double LinePrice(const string name)
  {
   if(ObjectFind(0, name) < 0) return(0);
   return(ObjectGetDouble(0, name, OBJPROP_PRICE));
  }

void UpdatePlanText()
  {
   LineTags();
   WriteChartInfo();             // the checklist follows the lines within a few seconds
   double e = LinePrice(PFX + "entry"), s = LinePrice(PFX + "stop");
   int x = g_x + S(10), maxw = g_w - S(20);
   int lh = TextH(8, FONT) + S(3);
   string t1, t2;
   color c2 = C_FAINT;
   if(e <= 0 && s <= 0)
     {
      t1 = "선 없이 보내면 지금 가격 · 손절 미정으로 갑니다";
      t2 = "진입·손절선 놓기 → 두 선을 끌어서 가격을 맞추세요";
     }
   else
     {
      t1 = "진입 " + Px(e) + "  ·  손절 " + Px(s);
      t2 = "선을 끌어서 옮기면 바로 바뀝니다";
      if(e > 0 && s > 0)
        {
         t1 += "  ·  거리 " + DoubleToString(MathAbs(e - s), _Digits);
         bool wrong = (g_side == "long" && s >= e) || (g_side == "short" && s <= e);
         if(wrong) { t2 = "손절이 " + (g_side == "long" ? "진입보다 위" : "진입보다 아래") + "에 있어요. 방향 확인"; c2 = clrRed; }
        }
     }
   Label(PFX + "plan",  x, g_planY,      Fit(t1, maxw, 9, FONT_B), C_INK, 9, FONT_B);
   Label(PFX + "plan2", x, g_planY + lh + S(2), Fit(t2, maxw, 8, FONT), c2, 8);
  }

// "진입 3661.71" / "손절 3658.67" written on the plan lines, moved with them
void LineTag(const string line, const string word, color clr)
  {
   string tag = line + "_tag";
   double p = LinePrice(line);
   if(p <= 0) { ObjectDelete(0, tag); return; }
   datetime t = iTime(_Symbol, _Period, 0);
   if(ObjectFind(0, tag) < 0)
     {
      ObjectCreate(0, tag, OBJ_TEXT, 0, t, p);
      ObjectSetString(0, tag, OBJPROP_FONT, FONT_B);
      ObjectSetInteger(0, tag, OBJPROP_FONTSIZE, 9);
      ObjectSetInteger(0, tag, OBJPROP_ANCHOR, ANCHOR_LEFT_UPPER);   // under the line: the pattern labels sit above theirs
      ObjectSetInteger(0, tag, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, tag, OBJPROP_HIDDEN, true);
     }
   ObjectMove(0, tag, 0, t, p);
   ObjectSetString(0, tag, OBJPROP_TEXT, "  " + word + " " + Px(p));
   ObjectSetInteger(0, tag, OBJPROP_COLOR, clr);
  }

void LineTags()
  {
   LineTag(PFX + "entry", "진입", g_side == "long" ? C_LONG : C_SHORT);
   LineTag(PFX + "stop",  "손절", C'170,170,180');
  }

void PlaceLines()
  {
   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick)) return;
   double hi[], lo[];
   double avg = 0;
   int n = MathMin(CopyHigh(_Symbol, _Period, 1, 20, hi), CopyLow(_Symbol, _Period, 1, 20, lo));
   for(int i = 0; i < n; i++) avg += hi[i] - lo[i];
   avg = n > 0 ? avg / n : 10 * _Point;
   double entry = g_side == "long" ? tick.ask : tick.bid;
   double stop  = g_side == "long" ? entry - 2 * avg : entry + 2 * avg;
   HLine(PFX + "entry", entry, g_side == "long" ? C_LONG : C_SHORT, STYLE_SOLID, 2, "계획 진입 (끌어서 옮기기)");
   HLine(PFX + "stop",  stop,  C'150,150,160', STYLE_DASH, 1, "계획 손절 (끌어서 옮기기)");
   UpdatePlanText();
   ChartRedraw();
  }

void HLine(const string name, double price, color clr, ENUM_LINE_STYLE style, int width, const string tip)
  {
   if(ObjectFind(0, name) < 0)
     {
      ObjectCreate(0, name, OBJ_HLINE, 0, 0, price);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, true);
      ObjectSetInteger(0, name, OBJPROP_SELECTED, true);
     }
   ObjectSetDouble(0, name, OBJPROP_PRICE, price);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetInteger(0, name, OBJPROP_STYLE, style);
   ObjectSetInteger(0, name, OBJPROP_WIDTH, width);
   ObjectSetString(0, name, OBJPROP_TOOLTIP, tip);
   ObjectSetString(0, name, OBJPROP_TEXT, tip);
  }

void SetSide(const string side)
  {
   g_side = side;
   BuildPanel();
   if(ObjectFind(0, PFX + "entry") >= 0)
      ObjectSetInteger(0, PFX + "entry", OBJPROP_COLOR, g_side == "long" ? C_LONG : C_SHORT);
   UpdatePlanText();
   ChartRedraw();
  }

//+------------------------------------------------------------------+
//| files                                                            |
//+------------------------------------------------------------------+
string PeriodName()
  {
   string p = EnumToString((ENUM_TIMEFRAMES)_Period);   // PERIOD_M15
   StringReplace(p, "PERIOD_", "");
   return(p);
  }

void WriteChartInfo()
  {
   int h = FileOpen(DIR + "chart_" + _Symbol + ".txt", FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON, '\t', CP_UTF8);
   if(h == INVALID_HANDLE) return;
   FileWriteString(h, "broker\t" + _Symbol + "\r\n");
   FileWriteString(h, "period\t" + PeriodName() + "\r\n");
   double e = LinePrice(PFX + "entry"), s = LinePrice(PFX + "stop");
   FileWriteString(h, "side\t" + g_side + "\r\n");
   FileWriteString(h, "price\t" + (e > 0 ? DoubleToString(e, _Digits) : "") + "\r\n");
   FileWriteString(h, "stop\t" + (s > 0 ? DoubleToString(s, _Digits) : "") + "\r\n");
   FileWriteString(h, "lots\t" + ObjectGetString(0, PFX + "lots", OBJPROP_TEXT) + "\r\n");
   FileClose(h);
  }

void SendRequest()
  {
   double e = LinePrice(PFX + "entry"), s = LinePrice(PFX + "stop");
   string note = ObjectGetString(0, PFX + "note", OBJPROP_TEXT);
   StringReplace(note, "\t", " ");
   string lots = ObjectGetString(0, PFX + "lots", OBJPROP_TEXT);
   string tmp = DIR + "req_" + _Symbol + "_" + IntegerToString((long)GetTickCount64()) + ".tmp";
   int h = FileOpen(tmp, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON, '\t', CP_UTF8);
   if(h == INVALID_HANDLE) { SetStat("요청 파일을 쓰지 못했습니다", clrRed); return; }
   FileWriteString(h, "broker\t" + _Symbol + "\r\n");
   FileWriteString(h, "period\t" + PeriodName() + "\r\n");
   FileWriteString(h, "side\t" + g_side + "\r\n");
   FileWriteString(h, "price\t" + (e > 0 ? DoubleToString(e, _Digits) : "") + "\r\n");
   FileWriteString(h, "stop\t" + (s > 0 ? DoubleToString(s, _Digits) : "") + "\r\n");
   FileWriteString(h, "lots\t" + lots + "\r\n");
   FileWriteString(h, "note\t" + note + "\r\n");
   FileClose(h);
   string done = tmp;
   StringReplace(done, ".tmp", ".txt");
   if(!FileMove(tmp, FILE_COMMON, done, FILE_COMMON | FILE_REWRITE))
     { SetStat("요청을 넘기지 못했습니다", clrRed); return; }
   g_sentAt = GetTickCount();
   GoButton();
   SetStat("보내는 중 · 처리 프로그램이 받으면 단계가 표시됩니다", C_SUB);
  }

void SetStat(const string text, color clr)
  {
   g_local = text;
   g_localClr = clr;
   g_localUntil = TimeLocal() + 6;
   ReadPanel();
  }

// one block of text, wrapped to the panel; continuation lines line up under the first word
void Row(int &y, const string text, color clr, int size = 9, string font = FONT, bool bullet = false, int gapAfter = 0)
  {
   if(text == "") return;
   string parts[];
   int indent = bullet ? S(14) : 0;
   int x = g_x + S(12);
   int n = Wrap(text, g_w - S(24) - indent, size, font, parts);
   int lh = TextH(size, font) + S(3);
   for(int i = 0; i < n && g_rows < MAXROWS; i++)
     {
      if(bullet && i == 0)
         Label(PFX + "b" + IntegerToString(g_rows), x, y, "•", clr, size, font);
      Label(PFX + "r" + IntegerToString(g_rows), x + indent, y, parts[i], clr, size, font);
      if(!(bullet && i == 0)) ObjectDelete(0, PFX + "b" + IntegerToString(g_rows));
      g_rows++;
      y += lh;
     }
   y += gapAfter;
  }

// one checklist line: mark · name · text (the text wraps under itself)
void Gate(int &y, const string mark, const string name, const string text)
  {
   if(g_rows >= MAXROWS) return;
   color mc = mark == "✕" ? clrRed : (mark == "△" ? clrDarkOrange : C'150,150,160');
   int x = g_x + S(12), tx = x + S(84);
   string id = IntegerToString(g_rows);
   Label(PFX + "gm" + id, x, y, mark, mc, 9, FONT_B);
   Label(PFX + "gn" + id, x + S(16), y, name, C_INK, 9, FONT_B);
   string parts[];
   int n = Wrap(text, g_x + g_w - S(12) - tx, 9, FONT, parts);
   int lh = TextH(9, FONT) + S(3);
   for(int i = 0; i < n && g_rows < MAXROWS; i++)
     {
      Label(PFX + "r" + IntegerToString(g_rows), tx, y, parts[i], mark == "–" ? C_SUB : C_BODY, 9, FONT);
      ObjectDelete(0, PFX + "b" + IntegerToString(g_rows));
      g_rows++;
      y += lh;
     }
   y += S(2);
  }

void Heading(int &y, const string text, color clr)
  {
   y += S(4);
   Row(y, text, clr, 8, FONT_B, false, S(2));
  }

void ReadPanel()
  {
   string lines[];
   int n = 0;
   bool connected = false;
   int h = FileOpen(DIR + "panel_" + _Symbol + ".txt", FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ | FILE_SHARE_WRITE, '\t', CP_UTF8);
   if(h != INVALID_HANDLE)
     {
      connected = true;
      while(!FileIsEnding(h) && n < 200)
        {
         string l = FileReadString(h);
         if(StringLen(l) == 0) continue;
         ArrayResize(lines, n + 1);
         lines[n++] = l;
        }
      FileClose(h);
     }

   string updated = "", worker = "", light = "grey", lightText = "", msg = "", status = "", stage = "", meta = "", err = "";
   string budget = "";
   string lvNow = "grey", lvAfter = "grey";
   // chart objects are redrawn from scratch each time the file changes
   bool fresh = false;
   for(int i = 0; i < n; i++)
     {
      string f[];
      int k = StringSplit(lines[i], '\t', f);
      if(k >= 2 && f[0] == "updated") { fresh = f[1] != g_updated; updated = f[1]; }
     }
   if(fresh && ShowLevels) { ObjectsDeleteAll(0, PFX + "lv"); ObjectsDeleteAll(0, PFX + "hit"); }
   int lv = 0, hit = 0;
   string oh = "", oc[], ow[], oi[], gm[], gn[], gt[];
   ArrayResize(oc, 0); ArrayResize(ow, 0); ArrayResize(oi, 0); ArrayResize(gm, 0); ArrayResize(gn, 0); ArrayResize(gt, 0);
   for(int i = 0; i < n; i++)
     {
      string f[];
      int k = StringSplit(lines[i], '\t', f);
      if(k < 1) continue;
      string key = f[0];
      if(key == "worker" && k >= 2) worker = f[1];
      else if(key == "light" && k >= 3) { light = f[1]; lightText = f[2]; }
      else if(key == "budget" && k >= 3) budget = "오늘 사용 $" + f[1] + " / $" + f[2];
      else if(key == "msg" && k >= 2) msg = f[1];
      else if(key == "error" && k >= 2) err = f[1];
      else if(key == "op" && k >= 4) { status = f[1]; stage = f[2]; meta = f[3]; }
      else if(key == "oh" && k >= 2) oh = f[1];
      else if(key == "oc" && k >= 2) { int m = ArraySize(oc); ArrayResize(oc, m + 1); oc[m] = f[1]; }
      else if(key == "ow" && k >= 2) { int m = ArraySize(ow); ArrayResize(ow, m + 1); ow[m] = f[1]; }
      else if(key == "oi" && k >= 2) { int m = ArraySize(oi); ArrayResize(oi, m + 1); oi[m] = f[1]; }
      else if(key == "olv" && k >= 3) { lvNow = f[1]; lvAfter = f[2]; }
      else if(key == "gate" && k >= 4)
        {
         int m = ArraySize(gm);
         ArrayResize(gm, m + 1); ArrayResize(gn, m + 1); ArrayResize(gt, m + 1);
         gm[m] = f[1]; gn[m] = f[2]; gt[m] = f[3];
        }
      else if(key == "level" && k >= 4 && fresh && ShowLevels)
        {
         double p = StringToDouble(f[1]);
         color c = f[2] == "bullish" ? C_LONG : C_SHORT;
         string name = PFX + "lv" + IntegerToString(lv++);
         ObjectCreate(0, name, OBJ_HLINE, 0, 0, p);
         ObjectSetInteger(0, name, OBJPROP_COLOR, c);
         ObjectSetInteger(0, name, OBJPROP_STYLE, STYLE_DOT);
         ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
         ObjectSetInteger(0, name, OBJPROP_BACK, true);
         string tip = f[3] + " " + Px(p) + (k >= 5 && f[4] != "" ? " · " + f[4] : "");
         ObjectSetString(0, name, OBJPROP_TOOLTIP, tip);
         string tname = name + "t";
         ObjectCreate(0, tname, OBJ_TEXT, 0, iTime(_Symbol, _Period, 0), p);
         ObjectSetString(0, tname, OBJPROP_TEXT, (f[2] == "bullish" ? "▲ " : "▼ ") + f[3] + " " + Px(p));
         ObjectSetString(0, tname, OBJPROP_TOOLTIP, tip);
         ObjectSetString(0, tname, OBJPROP_FONT, FONT);
         ObjectSetInteger(0, tname, OBJPROP_FONTSIZE, 8);
         ObjectSetInteger(0, tname, OBJPROP_COLOR, c);
         ObjectSetInteger(0, tname, OBJPROP_ANCHOR, ANCHOR_LEFT_LOWER);
         ObjectSetInteger(0, tname, OBJPROP_SELECTABLE, false);
        }
      else if(key == "hit" && k >= 5 && fresh && ShowLevels)
        {
         datetime t = (datetime)StringToInteger(f[1]);
         double p = StringToDouble(f[2]);
         bool up = f[3] == "bullish";
         string name = PFX + "hit" + IntegerToString(hit++);
         ObjectCreate(0, name, up ? OBJ_ARROW_UP : OBJ_ARROW_DOWN, 0, t, p);
         ObjectSetInteger(0, name, OBJPROP_COLOR, up ? C_LONG : C_SHORT);
         ObjectSetInteger(0, name, OBJPROP_ANCHOR, up ? ANCHOR_TOP : ANCHOR_BOTTOM);
         ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
         ObjectSetString(0, name, OBJPROP_TOOLTIP, f[4]);
        }
     }
   if(fresh) g_updated = updated;
   g_busy = status == "queued" || status == "running";
   GoButton();

   if(g_folded)
     {
      // title bar only: say on it whether an answer is on its way or has come
      string t = "Gold Lab · " + (g_busy ? "결과 기다리는 중" : (status == "done" ? "의견 도착 · 펼쳐서 보기" : "주문 기능 없음"));
      ObjectSetString(0, PFX + "title", OBJPROP_TEXT, t);
      ApplyFold();
      Rect(PFX + "bg", g_x, g_y, g_w, S(36), C'250,250,252', C'200,200,212');
      ChartRedraw();
      return;
     }
   ObjectSetString(0, PFX + "title", OBJPROP_TEXT, "Gold Lab 계획 점검 · 주문 기능 없음");

   // ---- the part that varies, top to bottom ----
   g_rows = 0;
   int y = g_dynY;

   // 1. my-pattern light
   if(!connected)
      Row(y, "처리 프로그램 연결 안 됨 · 이 컴퓨터의 Gold Lab이 켜져 있어야 합니다", clrDimGray, 9, FONT_B);
   else
      Row(y, lightText == "" ? "내 패턴 -" : lightText, LightColour(light), 9, FONT_B);

   // 2. status of the last request, then the budget on its own line
   string st = "";
   color sc = C_SUB;
   if(worker == "off") { st = "처리 프로그램 꺼짐 · 의견이 오지 않습니다"; sc = clrRed; }
   else if(g_local != "" && TimeLocal() < g_localUntil && status != "queued" && status != "running") { st = g_local; sc = g_localClr; }
   else if(msg != "" && status != "queued" && status != "running") st = msg;
   else if(status == "queued") st = meta + " · 대기 중";
   else if(status == "running") st = meta + " · " + stage;
   else if(status == "done") st = meta;
   else if(status != "") { st = meta + " · 실패: " + stage; sc = clrRed; }
   if(err != "" && st == "") { st = err; sc = clrRed; }
   y += S(2);
   Row(y, st, sc, 8);
   Row(y, budget, C_FAINT, 8);

   // the checklist: plain code on the numbers already on the chart, no model, follows the lines
   ObjectsDeleteAll(0, PFX + "gm");
   ObjectsDeleteAll(0, PFX + "gn");
   if(connected && ArraySize(gm) > 0)
     {
      y += S(6);
      Rect(PFX + "sep3", g_x + S(10), y, g_w - S(20), 1, C'215,215,225', C'215,215,225');
      y += S(6);
      Row(y, "점검표 · 선을 옮기면 몇 초 안에 바뀝니다", C_SUB, 8, FONT_B, false, S(2));
      for(int i = 0; i < ArraySize(gm); i++) Gate(y, gm[i], gn[i], gt[i]);
     }
   else
      ObjectDelete(0, PFX + "sep3");

   // 3. the answer
   if(status == "done")
     {
      y += S(6);
      Rect(PFX + "sep2", g_x + S(10), y, g_w - S(20), 1, C'215,215,225', C'215,215,225');
      y += S(8);
      Row(y, oh, C_INK, 10, FONT_B, false, S(2));
      if(ArraySize(oc) > 0)
        {
         Heading(y, "꼭 볼 점", C_SUB);
         for(int i = 0; i < ArraySize(oc); i++) Row(y, oc[i], C_BODY, 9, FONT, true, S(3));
        }
      bool red  = lvNow == "red" || lvAfter == "red";
      bool warn = red || lvNow == "amber" || lvAfter == "amber";
      string lvKo1 = lvNow == "red" ? "빨강" : (lvNow == "amber" ? "주황" : "회색");
      string lvKo2 = lvAfter == "red" ? "빨강" : (lvAfter == "amber" ? "주황" : "회색");
      if(ArraySize(ow) > 0 || warn)
        {
         Heading(y, warn ? "내 패턴 경고 · 지금 " + lvKo1 + " → 계획 뒤 " + lvKo2 : "내 계좌·내 패턴", red ? clrRed : (warn ? clrDarkOrange : C_SUB));
         for(int i = 0; i < ArraySize(ow); i++) Row(y, ow[i], C_BODY, 9, FONT, true, S(3));
        }
      if(ArraySize(oi) > 0)
        {
         Heading(y, "틀렸다고 볼 조건", C_SUB);
         for(int i = 0; i < ArraySize(oi); i++) Row(y, oi[i], C_BODY, 9, FONT, true, S(3));
        }
      y += S(4);
      Row(y, "계획 점검 자료이며 거래 권유가 아닙니다 · 전체 내용은 웹 차트", C_FAINT, 7);
     }
   else
      ObjectDelete(0, PFX + "sep2");

   // rows left over from a longer answer
   for(int r = g_rows; r < MAXROWS; r++)
     {
      ObjectDelete(0, PFX + "r" + IntegerToString(r));
      ObjectDelete(0, PFX + "b" + IntegerToString(r));
     }
   Rect(PFX + "bg", g_x, g_y, g_w, y - g_y + S(8), C'250,250,252', C'200,200,212');
   ApplyFold();
   ChartRedraw();
  }

//+------------------------------------------------------------------+
void OnChartEvent(const int id, const long &lparam, const double &dparam, const string &sparam)
  {
   if(id == CHARTEVENT_OBJECT_CLICK)
     {
      if(sparam == PFX + "long")  SetSide("long");
      else if(sparam == PFX + "short") SetSide("short");
      else if(sparam == PFX + "lines") { PlaceLines(); ObjectSetInteger(0, sparam, OBJPROP_STATE, false); }
      else if(sparam == PFX + "go")
        {
         ObjectSetInteger(0, sparam, OBJPROP_STATE, false);
         if(g_busy || (g_sentAt > 0 && GetTickCount() - g_sentAt < 15000))
            SetStat("앞 요청의 결과를 기다리는 중입니다", C_SUB);
         else
            SendRequest();
        }
      else if(sparam == PFX + "fold")  { g_folded = !g_folded; BuildPanel(); ReadPanel(); }
      ChartRedraw();
     }
   else if(id == CHARTEVENT_OBJECT_DRAG && (sparam == PFX + "entry" || sparam == PFX + "stop"))
      UpdatePlanText();
   else if(id == CHARTEVENT_OBJECT_DELETE && (sparam == PFX + "entry" || sparam == PFX + "stop"))
      UpdatePlanText();
   else if(id == CHARTEVENT_OBJECT_ENDEDIT && sparam == PFX + "lots")
      WriteChartInfo();
   else if(id == CHARTEVENT_CHART_CHANGE)
     {
      // the one-click trading box was switched on or off (Alt+T): move out of its way,
      // unless the user put the panel somewhere; a smaller window pulls it back inside
      int x = g_x, y = g_moved ? g_y : AutoY();
      Clamp(x, y);
      if(x != g_x || y != g_y) { g_x = x; g_y = y; BuildPanel(); ReadPanel(); }
     }
   else if(id == CHARTEVENT_MOUSE_MOVE)
     {
      int mx = (int)lparam, my = (int)dparam;
      bool down = ((int)StringToInteger(sparam) & 1) == 1;
      if(!g_drag)
        {
         // a press that starts on the title bar (not on the fold button) picks the panel up
         if(down && !g_wasDown && mx >= g_x && mx < g_x + g_w - S(60) && my >= g_y && my < g_y + S(32))
           {
            g_drag = true; g_dx = mx - g_x; g_dy = my - g_y;
            g_scroll = ChartGetInteger(0, CHART_MOUSE_SCROLL);
            ChartSetInteger(0, CHART_MOUSE_SCROLL, false);      // the chart stays put under the panel
           }
        }
      else if(down)
        {
         int nx = mx - g_dx, ny = my - g_dy;
         Clamp(nx, ny);
         if(nx != g_x || ny != g_y) { ShiftPanel(nx - g_x, ny - g_y); g_x = nx; g_y = ny; ChartRedraw(); }
        }
      else
        {
         g_drag = false;
         ChartSetInteger(0, CHART_MOUSE_SCROLL, g_scroll);
         g_moved = true;
         GlobalVariableSet(KeyX(), g_x);
         GlobalVariableSet(KeyY(), g_y);
         BuildPanel(); ReadPanel();
        }
      g_wasDown = down;
     }
  }
//+------------------------------------------------------------------+

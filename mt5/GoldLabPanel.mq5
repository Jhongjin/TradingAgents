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
#property version     "1.00"
#property description "Gold Lab 보조 패널 · 주문 기능 없음"

input int    PanelX     = 12;     // 패널 왼쪽 위치
input int    PanelY     = 28;     // 패널 위쪽 위치
input double DefaultLot = 0.01;   // 랏 기본값
input bool   ShowLevels = true;   // 패턴 확인선·화살표 그리기

#define PFX      "GL_"
#define DIR      "goldlab\\"
#define FONT     "Malgun Gothic"
#define FONT_B   "Malgun Gothic Bold"
#define W        360
#define WRAP     30
#define MAXROWS  24

string g_side    = "long";
bool   g_folded  = false;
string g_updated = "";
int    g_rows    = 0;

//+------------------------------------------------------------------+
int OnInit()
  {
   WriteChartInfo();
   BuildPanel();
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
   UpdatePlanText();
   ReadPanel();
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

void Button(const string name, int x, int y, int w, int h, const string text, color bg, color fg = clrWhite)
  {
   if(ObjectFind(0, name) < 0)
     {
      ObjectCreate(0, name, OBJ_BUTTON, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
      ObjectSetInteger(0, name, OBJPROP_ZORDER, 11);
      ObjectSetString(0, name, OBJPROP_FONT, FONT);
      ObjectSetInteger(0, name, OBJPROP_FONTSIZE, 9);
     }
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

void Edit(const string name, int x, int y, int w, const string text)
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
      ObjectSetInteger(0, name, OBJPROP_BORDER_COLOR, C'180,180,180');
      ObjectSetString(0, name, OBJPROP_TEXT, text);
     }
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_XSIZE, w);
   ObjectSetInteger(0, name, OBJPROP_YSIZE, 20);
  }

void Box(int height)
  {
   string name = PFX + "bg";
   if(ObjectFind(0, name) < 0)
     {
      ObjectCreate(0, name, OBJ_RECTANGLE_LABEL, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
      ObjectSetInteger(0, name, OBJPROP_ZORDER, 9);
      ObjectSetInteger(0, name, OBJPROP_BGCOLOR, C'250,250,252');
      ObjectSetInteger(0, name, OBJPROP_BORDER_TYPE, BORDER_FLAT);
      ObjectSetInteger(0, name, OBJPROP_COLOR, C'200,200,210');
     }
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, PanelX);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, PanelY);
   ObjectSetInteger(0, name, OBJPROP_XSIZE, W);
   ObjectSetInteger(0, name, OBJPROP_YSIZE, height);
  }

color LightColour(const string level)
  {
   if(level == "red")   return(clrRed);
   if(level == "amber") return(clrDarkOrange);
   return(clrDimGray);                   // grey is "no rule hit", never a safe state
  }

string Px(double v) { return(v > 0 ? DoubleToString(v, _Digits) : "-"); }

//+------------------------------------------------------------------+
//| the panel                                                        |
//+------------------------------------------------------------------+
void BuildPanel()
  {
   int x = PanelX + 10, y = PanelY + 8;
   Label(PFX + "title", x, y, "Gold Lab 계획 점검 · 주문 기능 없음", C'30,30,40', 10, FONT_B);
   Button(PFX + "fold", PanelX + W - 46, y - 2, 36, 20, g_folded ? "펼침" : "접기", C'120,120,135');
   y += 24;
   Label(PFX + "light", x, y, "처리 프로그램 기다리는 중", clrDimGray, 9, FONT_B);
   y += 22;
   Button(PFX + "long",  x,       y, 52, 24, "롱", g_side == "long"  ? C'214,48,49' : C'200,200,205', g_side == "long"  ? clrWhite : C'60,60,60');
   Button(PFX + "short", x + 56,  y, 52, 24, "숏", g_side == "short" ? C'37,99,235' : C'200,200,205', g_side == "short" ? clrWhite : C'60,60,60');
   Button(PFX + "lines", x + 114, y, 74, 24, "선 놓기", C'90,90,105');
   Label(PFX + "lotl", x + 196, y + 4, "랏", C'80,80,90');
   Edit(PFX + "lots", x + 214, y + 2, 50, DoubleToString(DefaultLot, 2));
   y += 30;
   Label(PFX + "notel", x, y + 3, "이유", C'80,80,90');
   Edit(PFX + "note", x + 30, y + 1, W - 50, "");
   y += 28;
   Label(PFX + "plan", x, y, "선을 놓지 않으면 지금 가격 · 손절 미정으로 보냅니다", C'80,80,90', 8);
   y += 20;
   Button(PFX + "go", x, y, W - 20, 28, "의견 받기", C'17,24,39');
   y += 36;
   Label(PFX + "stat", x, y, "", C'80,80,90', 8);
   g_rows = 0;
   Box(y - PanelY + 22);
   UpdatePlanText();
   ChartRedraw();
  }

double LinePrice(const string name)
  {
   if(ObjectFind(0, name) < 0) return(0);
   return(ObjectGetDouble(0, name, OBJPROP_PRICE));
  }

void UpdatePlanText()
  {
   double e = LinePrice(PFX + "entry"), s = LinePrice(PFX + "stop");
   if(e <= 0 && s <= 0) return;
   string t = "진입 " + Px(e) + " · 손절 " + Px(s);
   if(e > 0 && s > 0)
     {
      t += " · 거리 " + DoubleToString(MathAbs(e - s), _Digits);
      bool wrong = (g_side == "long" && s >= e) || (g_side == "short" && s <= e);
      if(wrong) t += " · 손절 방향 확인";
     }
   Label(PFX + "plan", PanelX + 10, (int)ObjectGetInteger(0, PFX + "plan", OBJPROP_YDISTANCE), t, C'60,60,70', 8);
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
   HLine(PFX + "entry", entry, g_side == "long" ? C'214,48,49' : C'37,99,235', STYLE_SOLID, 2, "계획 진입 (끌어서 옮기기)");
   HLine(PFX + "stop",  stop,  C'110,110,120', STYLE_DASH, 1, "계획 손절 (끌어서 옮기기)");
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
      ObjectSetInteger(0, PFX + "entry", OBJPROP_COLOR, g_side == "long" ? C'214,48,49' : C'37,99,235');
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
   SetStat("보내는 중 · 처리 프로그램이 받으면 단계가 표시됩니다", C'80,80,90');
  }

void SetStat(const string text, color clr)
  {
   Label(PFX + "stat", PanelX + 10, (int)ObjectGetInteger(0, PFX + "stat", OBJPROP_YDISTANCE), text, clr, 8);
   ChartRedraw();
  }

// split a long Korean sentence into lines of at most WRAP characters, at spaces when possible
int Wrap(const string text, string &out[])
  {
   ArrayResize(out, 0);
   string rest = text;
   while(StringLen(rest) > 0)
     {
      int take = MathMin(WRAP, StringLen(rest));
      if(take < StringLen(rest))
        {
         int cut = -1;
         for(int i = take; i > take / 2; i--)
            if(StringGetCharacter(rest, i) == ' ') { cut = i; break; }
         if(cut > 0) take = cut;
        }
      int n = ArraySize(out);
      ArrayResize(out, n + 1);
      out[n] = StringSubstr(rest, 0, take);
      rest = StringSubstr(rest, take);
      StringTrimLeft(rest);
     }
   return(ArraySize(out));
  }

void Row(int &y, const string text, color clr, int size = 9, string font = FONT, string bullet = "")
  {
   string parts[];
   int n = Wrap(text, parts);
   for(int i = 0; i < n && g_rows < MAXROWS; i++)
     {
      Label(PFX + "r" + IntegerToString(g_rows), PanelX + 12, y, (i == 0 ? bullet : (bullet == "" ? "" : "   ")) + parts[i], clr, size, font);
      g_rows++;
      y += size + 8;
     }
  }

void ReadPanel()
  {
   int h = FileOpen(DIR + "panel_" + _Symbol + ".txt", FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ | FILE_SHARE_WRITE, '\t', CP_UTF8);
   if(h == INVALID_HANDLE)
     {
      Label(PFX + "light", PanelX + 10, PanelY + 32, "처리 프로그램 연결 안 됨 (이 컴퓨터의 Gold Lab)", clrDimGray, 9, FONT_B);
      return;
     }
   string lines[];
   int n = 0;
   while(!FileIsEnding(h) && n < 200)
     {
      string l = FileReadString(h);
      if(StringLen(l) == 0) continue;
      ArrayResize(lines, n + 1);
      lines[n++] = l;
     }
   FileClose(h);

   string updated = "", worker = "", light = "grey", lightText = "", msg = "", status = "", stage = "", meta = "", err = "";
   string budget = "";
   string lvNow = "grey", lvAfter = "grey";
   int x = PanelX + 10;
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
   string oh = "", oc[], ow[], oi[];
   ArrayResize(oc, 0); ArrayResize(ow, 0); ArrayResize(oi, 0);
   for(int i = 0; i < n; i++)
     {
      string f[];
      int k = StringSplit(lines[i], '\t', f);
      if(k < 1) continue;
      string key = f[0];
      if(key == "worker" && k >= 2) worker = f[1];
      else if(key == "light" && k >= 3) { light = f[1]; lightText = f[2]; }
      else if(key == "budget" && k >= 3) budget = "오늘 $" + f[1] + " / $" + f[2];
      else if(key == "msg" && k >= 2) msg = f[1];
      else if(key == "error" && k >= 2) err = f[1];
      else if(key == "op" && k >= 4) { status = f[1]; stage = f[2]; meta = f[3]; }
      else if(key == "oh" && k >= 2) oh = f[1];
      else if(key == "oc" && k >= 2) { int m = ArraySize(oc); ArrayResize(oc, m + 1); oc[m] = f[1]; }
      else if(key == "ow" && k >= 2) { int m = ArraySize(ow); ArrayResize(ow, m + 1); ow[m] = f[1]; }
      else if(key == "oi" && k >= 2) { int m = ArraySize(oi); ArrayResize(oi, m + 1); oi[m] = f[1]; }
      else if(key == "olv" && k >= 3) { lvNow = f[1]; lvAfter = f[2]; }
      else if(key == "level" && k >= 4 && fresh && ShowLevels)
        {
         double p = StringToDouble(f[1]);
         color c = f[2] == "bullish" ? C'214,48,49' : C'37,99,235';
         string name = PFX + "lv" + IntegerToString(lv++);
         ObjectCreate(0, name, OBJ_HLINE, 0, 0, p);
         ObjectSetInteger(0, name, OBJPROP_COLOR, c);
         ObjectSetInteger(0, name, OBJPROP_STYLE, STYLE_DOT);
         ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
         ObjectSetInteger(0, name, OBJPROP_BACK, true);
         ObjectSetString(0, name, OBJPROP_TOOLTIP, f[3] + " " + Px(p));
         string tname = name + "t";
         ObjectCreate(0, tname, OBJ_TEXT, 0, iTime(_Symbol, _Period, 0), p);
         ObjectSetString(0, tname, OBJPROP_TEXT, (f[2] == "bullish" ? "▲ " : "▼ ") + f[3]);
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
         ObjectSetInteger(0, name, OBJPROP_COLOR, up ? C'214,48,49' : C'37,99,235');
         ObjectSetInteger(0, name, OBJPROP_ANCHOR, up ? ANCHOR_TOP : ANCHOR_BOTTOM);
         ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
         ObjectSetString(0, name, OBJPROP_TOOLTIP, f[4]);
        }
     }
   if(fresh) g_updated = updated;

   Label(PFX + "light", x, PanelY + 32, lightText == "" ? "내 패턴 -" : lightText, LightColour(light), 9, FONT_B);
   string head = "Gold Lab 계획 점검 · 주문 기능 없음";
   Label(PFX + "title", x, PanelY + 8, head, C'30,30,40', 10, FONT_B);

   // status line
   int sy = (int)ObjectGetInteger(0, PFX + "stat", OBJPROP_YDISTANCE);
   string st = "";
   color sc = C'80,80,90';
   if(worker == "off") { st = "처리 프로그램 꺼짐 · 의견이 오지 않습니다"; sc = clrRed; }
   else if(msg != "" && status != "queued" && status != "running") st = msg;
   else if(status == "queued") st = meta + " · 대기 중";
   else if(status == "running") st = meta + " · " + stage;
   else if(status == "done") st = meta + " · " + stage;
   else if(status != "") { st = meta + " · 실패: " + stage; sc = clrRed; }
   if(err != "") st = st == "" ? err : st;
   if(budget != "") st = st == "" ? budget : st + " · " + budget;
   if(StringLen(st) > 62) st = StringSubstr(st, 0, 61) + "…";   // a chart label holds 63 characters
   Label(PFX + "stat", x, sy, st, sc, 8);

   // result
   for(int r = 0; r < MAXROWS; r++) ObjectDelete(0, PFX + "r" + IntegerToString(r));
   g_rows = 0;
   int y = sy + 20;
   if(!g_folded && status == "done")
     {
      if(oh != "") { Row(y, oh, C'20,20,30', 9, FONT_B); y += 4; }
      if(ArraySize(oc) > 0) { Row(y, "꼭 볼 점", C'110,110,120', 8, FONT_B); for(int i = 0; i < ArraySize(oc); i++) Row(y, oc[i], C'40,40,50', 9, FONT, "· "); y += 4; }
      bool warn = lvNow == "red" || lvAfter == "red" || lvNow == "amber" || lvAfter == "amber";
      string lvKo1 = lvNow == "red" ? "빨강" : (lvNow == "amber" ? "주황" : "회색");
      string lvKo2 = lvAfter == "red" ? "빨강" : (lvAfter == "amber" ? "주황" : "회색");
      if(ArraySize(ow) > 0 || warn)
        {
         color wc = (lvNow == "red" || lvAfter == "red") ? clrRed : (warn ? clrDarkOrange : C'110,110,120');
         Row(y, warn ? "내 패턴 경고 · 지금 " + lvKo1 + " → 계획 뒤 " + lvKo2 : "내 계좌·내 패턴", wc, 8, FONT_B);
         for(int i = 0; i < ArraySize(ow); i++) Row(y, ow[i], C'40,40,50', 9, FONT, "· ");
         y += 4;
        }
      if(ArraySize(oi) > 0) { Row(y, "틀렸다고 볼 조건", C'110,110,120', 8, FONT_B); for(int i = 0; i < ArraySize(oi); i++) Row(y, oi[i], C'40,40,50', 9, FONT, "· "); }
      Row(y, "계획 점검 자료이며 거래 권유가 아닙니다", C'140,140,150', 7);
     }
   Box(y - PanelY + 10);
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
      else if(sparam == PFX + "go")    { ObjectSetInteger(0, sparam, OBJPROP_STATE, false); SendRequest(); }
      else if(sparam == PFX + "fold")  { g_folded = !g_folded; BuildPanel(); ReadPanel(); }
      ChartRedraw();
     }
   else if(id == CHARTEVENT_OBJECT_DRAG && (sparam == PFX + "entry" || sparam == PFX + "stop"))
      UpdatePlanText();
   else if(id == CHARTEVENT_OBJECT_DELETE && (sparam == PFX + "entry" || sparam == PFX + "stop"))
      Label(PFX + "plan", PanelX + 10, (int)ObjectGetInteger(0, PFX + "plan", OBJPROP_YDISTANCE), "선을 놓지 않으면 지금 가격 · 손절 미정으로 보냅니다", C'80,80,90', 8);
  }
//+------------------------------------------------------------------+

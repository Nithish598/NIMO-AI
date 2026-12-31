// NIMO — Windows UI Automation Helper (adapted from MIT-licensed Opensky).
// Reads the buttons of the window in front through Windows UI Automation.
// It runs in its own process, because a single app that doesn't answer can block
// it for good. Requests carry only a process ID, flags, a window token and a point.
//
// Releases contain it already built and signed, so nothing is compiled on
// people's computers. Build it with "npm run windows-helper".
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Automation;

[assembly: AssemblyTitle("Opensky screen controls")]
[assembly: AssemblyProduct("Opensky")]
[assembly: AssemblyVersion("1.0.0.0")]

public sealed class ControlInfo {
  public string id, role, name, value, automationId, className;
  public double x, y, width, height;
  public double? min, max, current;
  public bool? state;
  public bool enabled = true;
  public bool visible = true;

  public bool Same(ControlInfo other) {
    return other != null && id == other.id && role == other.role && name == other.name &&
      x == other.x && y == other.y && width == other.width && height == other.height &&
      state == other.state && enabled == other.enabled;
  }
}

public sealed class Place {
  public string id;
  public double x, y, width, height;

  public static Place From(Rect box) {
    return box.IsEmpty || box.Width < 1 || box.Height < 1 ? null :
      new Place { x = box.X, y = box.Y, width = box.Width, height = box.Height };
  }
}

public sealed class FocusInfo {
  public string window;
  public Place frame, field, outer, visible;
}

public sealed class ActiveWindow {
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern int GetWindowThreadProcessId(IntPtr window, out int pid);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
  [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr window);
  [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
  [DllImport("user32.dll")] static extern bool IsZoomed(IntPtr window);
  [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr window, out WindowRect rect);
  [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(
    IntPtr window, int attribute, out WindowRect rect, int size);
  struct WindowRect {
    public int left, top, right, bottom;
    public Place Box() {
      return new Place { x = left, y = top, width = right - left, height = bottom - top };
    }
  }
  [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
  [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr window, int flags);
  [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(Pixel point);
  struct Pixel { public int x, y; }

  public string window;
  public List<ControlInfo> controls = new List<ControlInfo>();
  public bool truncated;
  public bool pointerOnly;
  readonly IntPtr handle;
  readonly Pixel? anchor;
  readonly int owner, self;
  readonly bool fullMode;
  readonly bool allowSelf;
  readonly bool explicitHwnd;
  readonly AutomationElement root;
  readonly CacheRequest cache = new CacheRequest();
  readonly TreeWalker walker = TreeWalker.ControlViewWalker;
  readonly Stopwatch timer = Stopwatch.StartNew();
  int remaining = 512;
  AutomationElement target;

  static string Identity(AutomationElement element, string prefix) {
    int[] id = element.GetRuntimeId();
    if (id == null || id.Length == 0) throw new InvalidOperationException();
    using (var sha = SHA256.Create()) {
      var bytes = Encoding.UTF8.GetBytes(prefix + ":" + String.Join(".", id));
      return BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-", "").ToLowerInvariant();
    }
  }

  public ActiveWindow(int self) : this(self, null, IntPtr.Zero, false, false) {}

  public ActiveWindow(int self, int x, int y) : this(self, new Pixel { x = x, y = y }, IntPtr.Zero, false, false) {}

  public ActiveWindow(int self, IntPtr targetHwnd, bool fullMode, bool allowSelf)
    : this(self, null, targetHwnd, fullMode, allowSelf) {}

  ActiveWindow(int self, Pixel? point, IntPtr targetHwnd, bool fullMode, bool allowSelf) {
    this.self = self;
    this.fullMode = fullMode;
    this.allowSelf = allowSelf;
    this.explicitHwnd = targetHwnd != IntPtr.Zero;
    if (fullMode) remaining = 1024;
    // PER_MONITOR_AWARE_V2 keeps the native hit test in UIA physical pixels.
    if (SetThreadDpiAwarenessContext(new IntPtr(-4)) == IntPtr.Zero)
      throw new InvalidOperationException();
    anchor = point;
    if (targetHwnd != IntPtr.Zero) handle = targetHwnd;
    else handle = point.HasValue ? GetAncestor(WindowFromPoint(point.Value), 2) : GetForegroundWindow();
    GetWindowThreadProcessId(handle, out owner);
    if ((!allowSelf && (self <= 0 || owner == self)) || owner <= 0 || !Active())
      throw new InvalidOperationException();
    root = AutomationElement.FromHandle(handle);
    if ((!allowSelf && root.Current.ProcessId == self) || root.Current.IsPassword || root.Current.IsOffscreen)
      throw new InvalidOperationException();
    using (var app = Process.GetProcessById(owner))
      window = Identity(root, owner + ":" + app.StartTime.Ticks + ":" + handle);
    cache.Add(AutomationElement.ControlTypeProperty);
    cache.Add(AutomationElement.ProcessIdProperty);
    cache.Add(AutomationElement.IsPasswordProperty);
    cache.Add(AutomationElement.IsOffscreenProperty);
    cache.Add(AutomationElement.IsEnabledProperty);
    cache.Add(AutomationElement.BoundingRectangleProperty);
    cache.Add(AutomationElement.AutomationIdProperty);
    cache.Add(AutomationElement.ClassNameProperty);
    cache.Add(AutomationElement.IsTogglePatternAvailableProperty);
    cache.Add(AutomationElement.IsSelectionItemPatternAvailableProperty);
    cache.Add(AutomationElement.IsInvokePatternAvailableProperty);
    cache.Add(AutomationElement.IsExpandCollapsePatternAvailableProperty);
    cache.Add(AutomationElement.IsRangeValuePatternAvailableProperty);
    cache.Add(AutomationElement.NativeWindowHandleProperty);
  }

  public bool Active() {
    int pid;
    if (explicitHwnd) {
      return handle != IntPtr.Zero &&
        GetWindowThreadProcessId(handle, out pid) != 0 && pid == owner &&
        IsWindowVisible(handle) && !IsIconic(handle);
    }
    var front = GetForegroundWindow();
    bool visible = anchor.HasValue ?
      front != IntPtr.Zero && front != handle && GetAncestor(WindowFromPoint(anchor.Value), 2) == handle :
      front == handle;
    return handle != IntPtr.Zero && visible &&
      GetWindowThreadProcessId(handle, out pid) != 0 && pid == owner &&
      IsWindowVisible(handle) && (fullMode || IsWindowEnabled(handle)) && !IsIconic(handle);
  }

  // Which control gets the keys. Only an opaque ID and a place. Its name, kind
  // and text are never asked for.
  public static FocusInfo Focus(int self) {
    var view = new ActiveWindow(self);
    var info = new FocusInfo {
      window = view.window, frame = Place.From(view.root.Current.BoundingRectangle)
    };
    try {
      var element = AutomationElement.FocusedElement;
      if (element != null && element.Current.ProcessId != self && element.Current.HasKeyboardFocus &&
          !Automation.Compare(element, view.root)) {
        var field = Place.From(element.Current.BoundingRectangle);
        if (field != null) {
          field.id = Identity(element, view.window);
          info.field = field;
        }
      }
    } catch (Exception) {
      info.field = null;
    }
    // GetWindowRect includes invisible resize borders on maximized windows.
    // DWM reports the visible frame in the same physical screen coordinates.
    WindowRect outer, visible;
    if (IsZoomed(view.handle) && GetWindowRect(view.handle, out outer) &&
        DwmGetWindowAttribute(view.handle, 9 /* DWMWA_EXTENDED_FRAME_BOUNDS */,
          out visible, Marshal.SizeOf(typeof(WindowRect))) == 0) {
      info.outer = outer.Box();
      info.visible = visible.Box();
    }
    return view.Active() ? info : null;
  }

  bool Allowed(AutomationElement element) {
    var info = element.Cached;
    var type = info.ControlType;
    bool enabledOk = fullMode || info.IsEnabled;
    bool selfOk = allowSelf || info.ProcessId != self;
    return info.ProcessId > 0 && selfOk && enabledOk && !info.IsPassword && !info.IsOffscreen &&
      (type != ControlType.Window || fullMode || Inner(info.NativeWindowHandle));
  }

  // Settings, Calculator and other Store apps draw everything in a window inside
  // of the one in front. A dialog has its own, and is only read once it's in front.
  bool Inner(int native) {
    return native == 0 || GetAncestor(new IntPtr(native), 2 /* GA_ROOT */) == handle;
  }

  string Role(ControlType type) {
    if (type == ControlType.Button) return "button";
    if (type == ControlType.SplitButton) return "splitbutton";
    if (type == ControlType.Hyperlink) return "link";
    if (type == ControlType.CheckBox) return "checkbox";
    if (type == ControlType.TabItem) return "tab";
    if (type == ControlType.RadioButton) return "radio";
    if (type == ControlType.MenuItem) return "menuitem";
    if (type == ControlType.ListItem || type == ControlType.TreeItem || type == ControlType.DataItem) return "listitem";
    if (type == ControlType.ComboBox) return "combobox";
    if (type == ControlType.Slider) return "slider";
    if (type == ControlType.Edit) return "edit";
    if (type == ControlType.Spinner) return "spinner";
    if (fullMode) {
      if (type == ControlType.Document) return "document";
      if (type == ControlType.Menu || type == ControlType.MenuBar) return "menu";
      if (type == ControlType.ScrollBar) return "scrollbar";
      if (type == ControlType.List) return "list";
      if (type == ControlType.Table || type == ControlType.DataGrid) return "table";
      if (type == ControlType.Tree) return "tree";
      if (type == ControlType.ToolBar) return "toolbar";
      if (type == ControlType.StatusBar) return "statusbar";
      if (type == ControlType.ProgressBar) return "progressbar";
      if (type == ControlType.Window) return "dialog";
      if (type == ControlType.Tab) return "tabstrip";
      if (type == ControlType.Text) return "label";
    }
    return null;
  }

  AutomationElement Hit(int x, int y, AutomationElement expected = null) {
    var hwnd = WindowFromPoint(new Pixel { x = x, y = y });
    if (hwnd == IntPtr.Zero || GetAncestor(hwnd, 2 /* GA_ROOT */) != handle) return null;
    var element = AutomationElement.FromPoint(new Point(x, y));
    // A button's caption or icon, or a ComboBox/Slider thumb/text, can be deeper than its container.
    for (int i = 0; i < 6 && element != null; i++) {
      if (expected != null && Automation.Compare(element, expected)) return element;
      var type = element.Current.ControlType;
      if (type != ControlType.Text && type != ControlType.Image &&
          type != ControlType.Group && type != ControlType.Thumb &&
          type != ControlType.Pane && type != ControlType.Custom) return element;
      element = walker.GetParent(element);
    }
    return null;
  }

  // Ignore UIA defaults. A missing pattern must never look like "off".
  static bool? State(AutomationElement element, string role) {
    if (role == "checkbox" || role == "switch") {
      var value = element.GetCurrentPropertyValue(TogglePattern.ToggleStateProperty, true);
      if (value is ToggleState) {
        if ((ToggleState)value == ToggleState.On) return true;
        if ((ToggleState)value == ToggleState.Off) return false;
      }
    } else if (role == "radio" || role == "tab" || role == "listitem") {
      return element.GetCurrentPropertyValue(SelectionItemPattern.IsSelectedProperty, true) as bool?;
    } else if (role == "menuitem" || role == "combobox") {
      var value = element.GetCurrentPropertyValue(ExpandCollapsePattern.ExpandCollapseStateProperty, true);
      if (value is ExpandCollapseState) {
        if ((ExpandCollapseState)value == ExpandCollapseState.Expanded) return true;
        if ((ExpandCollapseState)value == ExpandCollapseState.Collapsed) return false;
      }
    }
    return null;
  }

  ControlInfo Read(AutomationElement element) {
    var info = element.Cached;
    string role = Role(info.ControlType);
    var box = info.BoundingRectangle;
    if (role == null || box.IsEmpty || box.Width < 1 || box.Height < 1) return null;
    // A bullet point on a web page is a list item too, but there's nothing to choose.
    if (!fullMode && role == "listitem" &&
        !(bool)element.GetCachedPropertyValue(AutomationElement.IsSelectionItemPatternAvailableProperty) &&
        !(bool)element.GetCachedPropertyValue(AutomationElement.IsInvokePatternAvailableProperty))
      return null;
    if (!fullMode) {
      int x = checked((int)Math.Floor(box.X + box.Width / 2));
      int y = checked((int)Math.Floor(box.Y + box.Height / 2));
      var hit = Hit(x, y, element);
      if (hit == null || !Automation.Compare(element, hit)) return null;
    }
    if (role == "button" && (bool)element.GetCachedPropertyValue(AutomationElement.IsTogglePatternAvailableProperty))
      role = "switch";
    string name = element.Current.Name ?? "";
    string autoId = info.AutomationId ?? "";
    string clsName = info.ClassName ?? "";
    bool isContainerOrInput = role == "edit" || role == "document" || role == "progressbar" ||
      role == "scrollbar" || role == "toolbar" || role == "statusbar" || role == "menu" ||
      role == "list" || role == "table" || role == "dialog" || role == "combobox" || role == "slider";
    if (!fullMode) {
      if (String.IsNullOrWhiteSpace(name) || name.Length > 120) return null;
    } else {
      if (String.IsNullOrWhiteSpace(name) && String.IsNullOrWhiteSpace(autoId) && !isContainerOrInput)
        return null;
      if (name.Length > 200) name = name.Substring(0, 200);
    }

    string valStr = null;
    double? rMin = null, rMax = null, rCur = null;
    try {
      if (role == "slider" || role == "spinner" || role == "progressbar" || role == "scrollbar") {
        object rp;
        if (element.TryGetCurrentPattern(RangeValuePattern.Pattern, out rp)) {
          var range = (RangeValuePattern)rp;
          rMin = range.Current.Minimum;
          rMax = range.Current.Maximum;
          rCur = range.Current.Value;
          valStr = rCur.Value.ToString("0.##");
        }
      } else if (role == "combobox") {
        object sp;
        if (element.TryGetCurrentPattern(SelectionPattern.Pattern, out sp)) {
          var sel = ((SelectionPattern)sp).Current.GetSelection();
          if (sel != null && sel.Length > 0) valStr = sel[0].Current.Name;
        }
        if (String.IsNullOrEmpty(valStr)) {
          object vp;
          if (element.TryGetCurrentPattern(ValuePattern.Pattern, out vp))
            valStr = ((ValuePattern)vp).Current.Value;
        }
      } else if (fullMode && (role == "edit" || role == "document")) {
        object vp;
        if (element.TryGetCurrentPattern(ValuePattern.Pattern, out vp)) {
          valStr = ((ValuePattern)vp).Current.Value;
        } else {
          object tp;
          if (element.TryGetCurrentPattern(TextPattern.Pattern, out tp)) {
            valStr = ((TextPattern)tp).DocumentRange.GetText(512);
          }
        }
        if (valStr != null && valStr.Length > 512) valStr = valStr.Substring(0, 512);
      }
    } catch (Exception) {
      // Optional value metadata
    }

    return new ControlInfo {
      id = Identity(element, info.ProcessId.ToString()), role = role, name = name, value = valStr,
      automationId = autoId, className = clsName,
      enabled = info.IsEnabled, visible = !info.IsOffscreen,
      min = rMin, max = rMax, current = rCur,
      state = State(element, role),
      x = box.X, y = box.Y, width = box.Width, height = box.Height
    };
  }

  bool Done(bool named) {
    // A local name lookup must finish the walk to establish uniqueness.
    // Keep the ordinary model map small even on a busy desktop.
    int limitMs = fullMode ? 1800 : (named ? 2200 : 600);
    int limitCount = fullMode ? 240 : 96;
    if (remaining <= 0 || timer.ElapsedMilliseconds >= limitMs ||
        (!named && controls.Count >= limitCount))
      truncated = true;
    return truncated;
  }

  public void Walk(bool named) { Visit(root, 0, named); }

  void Visit(AutomationElement parent, int depth, bool named) {
    if (Done(named) || (!named && depth >= 32)) return;
    var node = walker.GetFirstChild(parent, cache);
    if (depth >= 32 && node != null) { truncated = true; return; }
    while (node != null && !Done(named)) {
      remaining--;
      if (Allowed(node)) {
        var row = Read(node);
        if (row != null) controls.Add(row);
        Visit(node, depth + 1, named);
      }
      if (Done(named)) return;
      node = walker.GetNextSibling(node, cache);
    }
  }

  public void Probe(int x, int y) {
    var hit = Hit(x, y);
    if (hit == null) return;
    var node = hit.GetUpdatedCache(cache);
    var ancestor = node;
    for (int depth = 0; depth < 32 && ancestor != null; depth++) {
      if (!Allowed(ancestor)) return;
      ancestor = walker.GetParent(ancestor, cache);
      if (ancestor != null && Automation.Compare(ancestor, root)) {
        var row = Read(node);
        if (row == null) return;
        object pattern;
        bool hasActionPattern =
          node.TryGetCurrentPattern(InvokePattern.Pattern, out pattern) ||
          node.TryGetCurrentPattern(TogglePattern.Pattern, out pattern) ||
          node.TryGetCurrentPattern(SelectionItemPattern.Pattern, out pattern) ||
          node.TryGetCurrentPattern(ExpandCollapsePattern.Pattern, out pattern);
        pointerOnly = !hasActionPattern;
        if (!pointerOnly) target = node;
        controls.Add(row);
        return;
      }
    }
  }

  public bool Press() {
    if (target == null || controls.Count != 1) return false;
    var current = target.GetUpdatedCache(cache);
    if (!Allowed(current) || !controls[0].Same(Read(current)) ||
        !current.Current.IsEnabled || !Active()) return false;
    object pattern;
    if (target.TryGetCurrentPattern(InvokePattern.Pattern, out pattern)) {
      ((InvokePattern)pattern).Invoke();
      return true;
    }
    if (target.TryGetCurrentPattern(TogglePattern.Pattern, out pattern)) {
      ((TogglePattern)pattern).Toggle();
      return true;
    }
    if (target.TryGetCurrentPattern(SelectionItemPattern.Pattern, out pattern)) {
      ((SelectionItemPattern)pattern).Select();
      return true;
    }
    if (target.TryGetCurrentPattern(ExpandCollapsePattern.Pattern, out pattern)) {
      var ec = (ExpandCollapsePattern)pattern;
      if (ec.Current.ExpandCollapseState == ExpandCollapseState.Expanded) ec.Collapse();
      else ec.Expand();
      return true;
    }
    return false;
  }
}

// Reads one request per line from Opensky and answers on its own output. It has
// no window, opens no files and no connections, and ends with its input.
public static class Helper {
  static readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 1 << 20 };
  static StreamWriter writer;

  static void Send(object value) { writer.WriteLine(json.Serialize(value)); }

  static object Get(IDictionary<string, object> request, string key) {
    object value;
    return request.TryGetValue(key, out value) ? value : null;
  }
  static int Number(IDictionary<string, object> request, string key) {
    object value = Get(request, key);
    return value is int ? (int)value : 0;
  }
  static bool Flag(IDictionary<string, object> request, string key) {
    object value = Get(request, key);
    return value is bool && (bool)value;
  }

  [MTAThread]
  public static int Main() {
    writer = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true };
    var reader = new StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false));
    try {
      string line = reader.ReadLine();
      if (line == null) return 0;
      var request = json.Deserialize<Dictionary<string, object>>(line);
      return Flag(request, "follow") ? Follow(reader, line) : Once(reader, request);
    } catch (Exception) {
      // The reason could quote another app, so only say that it failed.
      return 1;
    }
  }

  // Starting takes a moment, so this one stays and answers until its input
  // closes. It only reads, and looks again every time.
  static int Follow(TextReader reader, string line) {
    for (; line != null; line = reader.ReadLine()) {
      var request = json.Deserialize<Dictionary<string, object>>(line);
      int self = Number(request, "self");
      var window = Get(request, "window") as string;
      var reply = new Dictionary<string, object> { { "id", Get(request, "id") }, { "focus", null } };
      try {
        if (Flag(request, "named") && self != 0) {
          // Never cache a previous walk. Only the process is reused.
          var view = new ActiveWindow(self);
          view.Walk(true);
          if (view.Active()) reply["view"] = view;
        } else if (window != null) {
          var view = new ActiveWindow(self);
          if (view.window == window) {
            view.Probe(Number(request, "x"), Number(request, "y"));
            if (view.Active()) reply["view"] = view;
          }
        } else if (self != 0) reply["focus"] = ActiveWindow.Focus(self);
      } catch (Exception) {
        // An app that can't be read right now is unknown.
      }
      Send(reply);
    }
    return 0;
  }

  static int Once(TextReader reader, IDictionary<string, object> request) {
    // Starting took until here. From now on the app is being asked.
    Send("ready");
    int self = Number(request, "self");
    int hwndNum = Number(request, "hwnd");
    bool full = Flag(request, "full");
    bool allowSelf = Flag(request, "allowSelf");
    var at = Get(request, "at") as IDictionary<string, object>;
    var window = Get(request, "window") as string;
    IntPtr targetHwnd = hwndNum != 0 ? new IntPtr(hwndNum) : IntPtr.Zero;
    ActiveWindow view;
    if (at != null) {
      view = new ActiveWindow(self, Number(at, "x"), Number(at, "y"));
    } else if (full || targetHwnd != IntPtr.Zero || allowSelf) {
      view = new ActiveWindow(self, targetHwnd, full, allowSelf);
    } else {
      view = new ActiveWindow(self);
    }
    if (window == null) view.Walk(Flag(request, "named") || full);
    else if (window != view.window) return 1;
    else view.Probe(Number(request, "x"), Number(request, "y"));
    if (!view.Active()) return 1;
    Send(view);
    if (Flag(request, "press") && reader.ReadLine() == "invoke") Send(view.Press());
    return 0;
  }
}

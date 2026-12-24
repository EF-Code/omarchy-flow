import QtQuick
import QtQuick.Controls
import qs.Commons as Commons
import qs.Ui

// Settings-scoped single-select dropdown. Trigger row paints with the kit's focus
// chrome; the popup anchors below and uses Commons.Color.popups.background +
// Commons.Color.popups.border so it reads as a panel surface rather than the
// platform-native ComboBox look.
//
// `options` accepts either a plain string[] or an array of
// { value, label } objects (label is what we render; value is what we
// emit). Mixing is fine — each row is interpreted independently.
//
// Keyboard: Tab to focus the trigger, Enter/Space opens, Esc closes,
// j/k or Up/Down walks options inside the open popup, Enter selects.
// A sibling SearchableDropdown reuses the same visuals but adds an
// embedded filter input — keep the two separate so each stays simple.
Item {
  id: root

  property string label: ""
  property string value: ""
  property var options: []

  property color foreground: Commons.Color.popups.text
  property color background: Commons.Color.popups.background
  property color popupBorder: Commons.Color.popups.border
  property color accent: Commons.Color.accent
  readonly property var popupBorderSpec: Commons.Border.localOrSurfaceSpec("popups", "border", popupBorder, Commons.Color.popups.border, Commons.Style.normalBorderWidth)
  property string fontFamily: Commons.Style.font.family
  property int rowHeight: Commons.Style.spacing.controlHeight
  property int popupRowHeight: Commons.Style.spacing.popupRowHeight
  property bool showLabel: true

  // Panel-cursor flag. When true, the trigger renders the shared
  // hover-cursor state. Active Qt focus defaults to the same visuals.
  // Emits `hovered(bool)` on pointer enter/leave so the panel can keep
  // its cursor state in sync with the mouse.
  property bool hasCursor: false

  // popupOpen + open()/close()/toggle() let a parent panel know when the
  // dropdown owns keys (its embedded ListView is active) and suspend its
  // own keyCatcher so j/k inside the popup don't double-drive the panel
  // cursor.
  readonly property bool popupOpen: popup.opened
  function open() { popup.open() }
  function close() { popup.close() }
  function toggle() { popup.opened ? popup.close() : popup.open() }

  signal changed(string value)
  signal hovered(bool isHovered)

  function optionValue(o) {
    var v = (o && typeof o === "object") ? String(o.value) : String(o)
    if (v.length > 256) v = v.slice(0, 256)
    return v
  }
  function optionLabel(o) {
    var l = (o && typeof o === "object") ? String(o.label) : String(o)
    if (l.length > 256) l = l.slice(0, 256)
    return l
  }
  function currentLabel() {
    var v = String(value)
    if (v.length > 256) v = v.slice(0, 256)
    var capped = Math.min(options.length, 32)
    for (var i = 0; i < capped; i++) {
      if (optionValue(options[i]) === v) return optionLabel(options[i])
    }
    return v
  }

  implicitWidth: Commons.Style.spacing.dropdownWidth
  implicitHeight: showLabel && label !== "" ? rowHeight + Commons.Style.spacing.huge : rowHeight

  Column {
    anchors.fill: parent
    spacing: Commons.Style.spacing.labelGap

    Text {
      visible: root.showLabel && root.label !== ""
      text: root.label
      color: Qt.darker(root.foreground, 1.4)
      font.family: root.fontFamily
      font.pixelSize: Commons.Style.font.caption
      font.bold: true
      textFormat: Text.PlainText
    }

    BorderSurface {
      id: trigger
      width: parent.width
      height: root.rowHeight
      radius: Commons.Style.cornerRadius

      readonly property bool _focused: trigger.activeFocus
      readonly property bool _hot: triggerHover.hovered || root.hasCursor
      readonly property var _borderSpec: Commons.Border.controlSpec(trigger._focused ? "focus" : (trigger._hot ? "hover-cursor" : "normal"), root.foreground, root.accent)

      color: Commons.Style.controlFill(trigger._focused, trigger._hot, root.foreground, root.accent)
      borderSpec: _borderSpec

      activeFocusOnTab: true

      HoverHandler {
        id: triggerHover
        onHoveredChanged: root.hovered(hovered)
      }

      Keys.onPressed: function(event) {
        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter
            || event.key === Qt.Key_Space || event.key === Qt.Key_Down) {
          popup.opened ? popup.close() : popup.open()
          event.accepted = true
        } else if (event.key === Qt.Key_Escape && popup.opened) {
          popup.close(); event.accepted = true
        }
      }

      Text {
        anchors.left: parent.left
        anchors.right: chevron.left
        anchors.verticalCenter: parent.verticalCenter
        anchors.leftMargin: trigger.borderLeft + Commons.Style.spacing.controlPaddingX
        anchors.rightMargin: trigger.borderRight + Commons.Style.spacing.md
        text: root.currentLabel()
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.body
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }

      Text {
        id: chevron
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.rightMargin: trigger.borderRight + Commons.Style.spacing.controlGap
        text: "󰅀"
        color: Qt.darker(root.foreground, 1.2)
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.body
        textFormat: Text.PlainText
      }

      MouseArea {
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        onClicked: {
          trigger.forceActiveFocus()
          popup.opened ? popup.close() : popup.open()
        }
      }

      Popup {
        id: popup
        x: 0
        y: trigger.height + Commons.Style.spacing.xxs
        width: trigger.width
        readonly property int cappedCount: Math.min(root.options.length, 32)
        implicitHeight: Math.min(popup.cappedCount * root.popupRowHeight + Math.max(0, popup.cappedCount - 1) * Commons.Style.spacing.labelGap + Commons.Style.spacing.xxs,
                                 root.popupRowHeight * 8 + 7 * Commons.Style.spacing.labelGap + Commons.Style.spacing.xxs)
        padding: Commons.Style.spacing.hairline
        leftPadding: Commons.Border.left(root.popupBorderSpec) + Commons.Style.spacing.hairline
        rightPadding: Commons.Border.right(root.popupBorderSpec) + Commons.Style.spacing.hairline
        topPadding: Commons.Border.top(root.popupBorderSpec) + Commons.Style.spacing.hairline
        bottomPadding: Commons.Border.bottom(root.popupBorderSpec) + Commons.Style.spacing.hairline
        focus: true
        // The trigger is the popup's logical parent. The stock default
        // closes on any outside press, which races with the trigger's
        // toggle handler and immediately reopens the popup when the user
        // taps the open trigger to collapse it.
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent

        background: BorderSurface {
          color: root.background
          borderSpec: root.popupBorderSpec
          radius: Commons.Style.cornerRadius
        }

        onOpened: {
          optionList.currentIndex = Math.max(0, optionList.indexOfValue(root.value))
          optionList.forceActiveFocus()
        }

        contentItem: ListView {
          id: optionList
          spacing: Commons.Style.spacing.labelGap

          Keys.priority: Keys.BeforeItem
          Keys.onPressed: function(event) {
            var cap = Math.min(root.options.length, 32)
            if (event.key === Qt.Key_Escape) { popup.close(); event.accepted = true }
            else if (event.key === Qt.Key_Down || event.text === "j") {
              optionList.currentIndex = Math.min(cap - 1, optionList.currentIndex + 1)
              event.accepted = true
            } else if (event.key === Qt.Key_Up || event.text === "k") {
              optionList.currentIndex = Math.max(0, optionList.currentIndex - 1)
              event.accepted = true
            } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
              optionList.selectCurrent(); event.accepted = true
            }
          }
          implicitHeight: contentHeight
          clip: true
          boundsBehavior: Flickable.StopAtBounds
          model: root.options.slice(0, Math.min(root.options.length, 32))
          currentIndex: -1

          function indexOfValue(v) {
            var sv = String(v)
            if (sv.length > 256) sv = sv.slice(0, 256)
            var cap = Math.min(root.options.length, 32)
            for (var i = 0; i < cap; i++)
              if (root.optionValue(root.options[i]) === sv) return i
            return -1
          }

          function selectCurrent() {
            var cap = Math.min(root.options.length, 32)
            if (currentIndex < 0 || currentIndex >= cap) return
            var v = root.optionValue(root.options[currentIndex])
            if (v.length > 256) v = v.slice(0, 256)
            root.changed(v)
            popup.close()
          }

          delegate: Rectangle {
            required property var modelData
            required property int index
            width: optionList.width
            height: root.popupRowHeight
            color: index === optionList.currentIndex
              ? Commons.Style.hoverFillFor(root.foreground, root.accent)
              : "transparent"

            Text {
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.leftMargin: Commons.Style.spacing.controlPaddingX
              anchors.rightMargin: Commons.Style.spacing.controlPaddingX
              text: root.optionLabel(modelData)
              color: index === optionList.currentIndex ? Commons.Style.hoverStateColor(root.foreground, root.accent) : root.foreground
              font.family: root.fontFamily
              font.pixelSize: Commons.Style.font.body
              elide: Text.ElideRight
              textFormat: Text.PlainText
            }

            MouseArea {
              anchors.fill: parent
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onPositionChanged: optionList.currentIndex = parent.index
              onClicked: optionList.selectCurrent()
            }
          }
        }
      }
    }
  }
}

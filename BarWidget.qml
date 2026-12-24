import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons as Commons
import qs.Ui
import "FlowPaths.js" as FlowPaths

BarWidget {
  id: root
  moduleName: "io.github.ef-code.omarchy-flow"

  readonly property string flowctlPath: FlowPaths.localPath(Qt.resolvedUrl("scripts/flowctl"))
  readonly property bool isRecording: modelState.isRecording
  readonly property bool isPaused: modelState.isPaused
  readonly property string selectedModel: modelState.ready ? modelState.selectedModel : ""
  readonly property bool modelBusy: modelState.saving
  readonly property bool canRecord: modelState.ready && !modelBusy && !modelState.selectionRetired && !modelState.selectionUnavailable
  readonly property string displayedModel: {
    var model = modelCatalog.find(modelState.displayedModel)
    return model ? model.shortName : (modelState.selectionUnavailable ? "Model unavailable" : modelState.displayedModel || "Model unavailable")
  }
  property bool menuOpen: false
  property bool settingsOpen: false

  readonly property var modelOptions: modelCatalog.models

  FlowModelCatalog {
    id: modelCatalog
    flowctlPath: root.flowctlPath
  }

  FlowModelState {
    id: modelState
    flowctlPath: root.flowctlPath
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  function runAction(action, extraArg) {
    if (actionProcess.running) return false
    var cmd = [root.flowctlPath, "qml", action]
    if (action === "toggle" || action === "toggle-submit" || action === "start") {
      cmd = modelState.recordingCommand(action)
      if (cmd.length === 0) return false
    } else if (extraArg !== undefined && extraArg !== null && String(extraArg).trim() !== "") {
      cmd.push(String(extraArg))
    }
    actionProcess.command = cmd
    actionProcess.running = true
    return true
  }

  function refreshStatus() { modelState.refresh() }

  function close() {
    root.menuOpen = false
    root.settingsOpen = false
  }

  function openSettings() {
    modelCatalog.refresh()
    root.menuOpen = false
    root.settingsOpen = true
    settingsView.settingsPage = "overview"
    settingsView.reloadSettings()
  }

  function returnToMenu() {
    root.settingsOpen = false
    Qt.callLater(function() { root.menuOpen = true })
  }

  function closeAfterAction(action, extraArg) {
    if (!root.runAction(action, extraArg)) return false
    root.close()
    return true
  }

  function selectModel(modelId, closeMenus) {
    if (closeMenus === undefined) closeMenus = true
    if (actionProcess.running || !modelState.selectModel(modelId)) return
    if (closeMenus) root.close()
  }

  onMenuOpenChanged: {
    // Refresh on opening so a selection made from the pill is visible in the
    // menu immediately, even if it landed between periodic status polls.
    if (menuOpen) { root.refreshStatus(); modelCatalog.refresh() }
  }

  function toggleRecording(): bool {
    if (!root.runAction("toggle")) return false
    return true
  }

  Process {
    id: actionProcess
    command: []
    onRunningChanged: {
      if (!running) {
        root.refreshStatus()
      }
    }
    Component.onDestruction: if (running) running = false
  }

  Timer {
    id: actionWatchdog
    interval: 130000
    running: actionProcess.running
    onTriggered: actionProcess.running = false
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: ""
    iconComponent: flowIcon
    active: root.isRecording
    useActiveColor: true
    activeColor: root.isPaused ? "#FBBF24" : Commons.Color.accent

    tooltipText: root.isRecording
      ? ("Omarchy Flow: " + (root.isPaused ? "Paused" : "Recording") + " (" + root.displayedModel + ") — Left-Click for Menu")
      : ("Omarchy Flow: Voice Dictation (" + root.displayedModel + ") — Left-Click for Menu, Right-Click for Quick Action")

    onPressed: function(buttonCode) {
      if (buttonCode === Qt.RightButton) {
        root.toggleRecording()
      } else if (buttonCode === Qt.LeftButton) {
        root.menuOpen = !root.menuOpen
      }
    }
  }

  Component.onCompleted: {
    settingsView.settingsPage = "overview"
    Qt.callLater(root.refreshStatus)
  }

  PopupCard {
    id: menuPopup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.menuOpen
    contentWidth: menuPopup.fittedContentWidth(Commons.Style.space(320))
    contentHeight: menuPopup.fittedContentHeight(menuColumn.implicitHeight)

    readonly property color foreground: Commons.Color.popups.text
    readonly property color mutedForeground: Qt.rgba(foreground.r, foreground.g, foreground.b, 0.68)

    Column {
      id: menuColumn
      anchors.fill: parent
      spacing: Commons.Style.space(8)

      Row {
        width: parent.width
        spacing: Commons.Style.space(10)

        Loader {
          width: Commons.Style.space(28)
          height: Commons.Style.space(32)
          anchors.verticalCenter: parent.verticalCenter
          sourceComponent: flowIcon
        }

        Column {
          width: parent.width - Commons.Style.space(38)
          spacing: Commons.Style.space(2)
          anchors.verticalCenter: parent.verticalCenter

          Text {
            text: "Omarchy Flow"
            color: menuPopup.foreground
            font.family: root.bar ? root.bar.fontFamily : Commons.Style.font.family
            font.pixelSize: Commons.Style.font.subtitle
            font.bold: true
            textFormat: Text.PlainText
          }

          Text {
            text: root.isRecording
              ? ((root.isPaused ? "Paused · " : "Recording · ") + root.displayedModel)
              : (root.canRecord ? "Ready to dictate" : (modelState.selectionRetired ? "Choose a new model" : "Model unavailable"))
            color: menuPopup.mutedForeground
            font.family: root.bar ? root.bar.fontFamily : Commons.Style.font.family
            font.pixelSize: Commons.Style.font.caption
            textFormat: Text.PlainText
          }
        }
      }

      PanelSeparator { foreground: menuPopup.foreground }

      Text {
        text: modelState.recordingModel ? "Speech model for next recording" : "Speech model"
        color: menuPopup.foreground
        font.family: root.bar ? root.bar.fontFamily : Commons.Style.font.family
        font.pixelSize: Commons.Style.font.caption
        font.bold: true
        textFormat: Text.PlainText
      }

      Flickable {
        id: modelScroller
        width: parent.width
        height: Math.min(modelColumn.height, Commons.Style.space(284))
        contentHeight: modelColumn.height
        contentWidth: width
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        Column {
          id: modelColumn
          width: modelScroller.width
          height: root.modelOptions.length * Commons.Style.space(44) + Math.max(0, root.modelOptions.length - 1) * Commons.Style.space(4)
          spacing: Commons.Style.space(4)

          Repeater {
            model: root.modelOptions

            BorderSurface {
              id: modelRow
              required property var modelData
              required property int index

              width: modelColumn.width
              height: Commons.Style.space(44)
              readonly property bool selected: root.selectedModel === modelData.id
              readonly property bool hovered: modelMouse.containsMouse
              opacity: actionProcess.running || root.modelBusy ? 0.55 : 1.0
              color: selected
                ? Commons.Style.selectedFillFor(menuPopup.foreground, Commons.Color.accent)
                : hovered ? Commons.Style.hoverFillFor(menuPopup.foreground, Commons.Color.accent) : "transparent"
              borderSpec: selected
                ? Commons.Border.controlSpec("selected", menuPopup.foreground, Commons.Color.accent)
                : hovered ? Commons.Border.controlSpec("hover-cursor", menuPopup.foreground, Commons.Color.accent) : Commons.Border.none()

              Row {
                anchors.fill: parent
                anchors.leftMargin: Commons.Style.space(10)
                anchors.rightMargin: Commons.Style.space(10)
                spacing: Commons.Style.space(8)

                Column {
                  width: parent.width - checkSlot.width - parent.spacing
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Commons.Style.space(1)

                  Text {
                    width: parent.width
                    text: modelData.title
                    color: menuPopup.foreground
                    font.family: root.bar ? root.bar.fontFamily : Commons.Style.font.family
                    font.pixelSize: Commons.Style.font.body
                    font.bold: modelRow.selected
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                  }

                  Text {
                    width: parent.width
                    text: modelData.desc
                    color: menuPopup.mutedForeground
                    font.family: root.bar ? root.bar.fontFamily : Commons.Style.font.family
                    font.pixelSize: Commons.Style.font.caption
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                  }
                }

                Item {
                  id: checkSlot
                  width: Commons.Style.space(16)
                  height: parent.height

                  Text {
                    anchors.centerIn: parent
                    visible: modelRow.selected
                    text: "✓"
                    color: Commons.Color.accent
                    font.family: root.bar ? root.bar.fontFamily : Commons.Style.font.family
                    font.pixelSize: Commons.Style.font.body
                    font.bold: true
                    textFormat: Text.PlainText
                  }
                }
              }

              MouseArea {
                id: modelMouse
                anchors.fill: parent
                enabled: !actionProcess.running && !root.modelBusy
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: root.selectModel(modelData.id)
              }
            }
          }
        }
      }

      PanelSeparator { foreground: menuPopup.foreground }

      Text {
        text: root.isRecording ? "Recording controls" : "Quick actions"
        color: menuPopup.foreground
        font.family: root.bar ? root.bar.fontFamily : Commons.Style.font.family
        font.pixelSize: Commons.Style.font.caption
        font.bold: true
        textFormat: Text.PlainText
      }

      Row {
        width: parent.width
        spacing: Commons.Style.space(6)

        Button {
          visible: !root.isRecording
          text: "Start dictation"
          foreground: menuPopup.foreground
          accent: Commons.Color.accent
          bordered: true
          enabled: !actionProcess.running && !root.modelBusy && root.canRecord
          onClicked: root.closeAfterAction("start")
        }

        Button {
          visible: !root.isRecording
          text: "Start & submit"
          foreground: menuPopup.foreground
          accent: Commons.Color.accent
          bordered: true
          enabled: !actionProcess.running && !root.modelBusy && (root.isRecording || root.canRecord)
          onClicked: root.closeAfterAction("toggle-submit")
        }

        Button {
          visible: root.isRecording
          text: root.isPaused ? "Resume" : "Pause"
          foreground: menuPopup.foreground
          accent: Commons.Color.accent
          bordered: true
          enabled: !actionProcess.running
          onClicked: root.closeAfterAction("pause")
        }

        Button {
          visible: root.isRecording
          text: "Transcribe"
          foreground: menuPopup.foreground
          accent: Commons.Color.accent
          bordered: true
          enabled: !actionProcess.running
          onClicked: root.closeAfterAction("stop")
        }

        Button {
          visible: root.isRecording
          text: "Cancel"
          foreground: menuPopup.foreground
          accent: Commons.Color.accent
          bordered: true
          enabled: !actionProcess.running
          onClicked: root.closeAfterAction("cancel")
        }
      }

      Text {
        width: parent.width
        text: "Left-click opens this menu · Right-click is a quick recording action"
        color: menuPopup.mutedForeground
        font.family: root.bar ? root.bar.fontFamily : Commons.Style.font.family
        font.pixelSize: Commons.Style.font.caption
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
      }

      Button {
        width: parent.width
        text: "Settings  ›"
        leftAlign: true
        foreground: menuPopup.foreground
        accent: Commons.Color.accent
        bordered: true
        enabled: !actionProcess.running && !root.modelBusy
        onClicked: root.openSettings()
      }
    }
  }

  PopupCard {
    id: settingsPopup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.settingsOpen
    contentWidth: settingsPopup.fittedContentWidth(Commons.Style.space(500))
    contentHeight: settingsPopup.fittedContentHeight(settingsView.implicitHeight)

    SettingsView {
      id: settingsView
      anchors.fill: parent
      bar: root.bar
      flowctlPath: root.flowctlPath
      selectedModel: root.selectedModel
      selectionRetired: modelState.selectionRetired
      selectionUnavailable: modelState.selectionUnavailable
      recordingModel: modelState.ready ? modelState.recordingModel : ""
      modelOptions: modelCatalog.dropdownOptions
      selectedProvider: {
        var model = modelCatalog.find(root.selectedModel)
        return model ? model.provider : ""
      }
      onRefreshModelsRequested: modelCatalog.refresh()
      onCloseRequested: root.returnToMenu()
      onModelRequested: function(modelId) { root.selectModel(modelId, false) }
    }
  }

  Component {
    id: flowIcon

    Item {
      id: flowIconRoot
      anchors.fill: parent

      property color barColor: button.foreground

      Behavior on barColor {
        ColorAnimation { duration: 160 }
      }

      opacity: root.isPaused ? 0.55 : 1.0

      Behavior on opacity {
        NumberAnimation { duration: 160 }
      }

      Row {
        id: flowMark
        anchors.centerIn: parent
        spacing: 1.5

        // Match the five waveform bars in Pill.qml without imposing a palette.
        Rectangle {
          width: 2
          radius: 1
          anchors.verticalCenter: parent.verticalCenter
          property real animatedHeight: 8
          height: root.isRecording && !root.isPaused ? animatedHeight : 8
          color: flowIconRoot.barColor

          SequentialAnimation on animatedHeight {
            running: root.isRecording && !root.isPaused
            loops: Animation.Infinite
            NumberAnimation { to: 11; duration: 280; easing.type: Easing.InOutSine }
            NumberAnimation { to: 5; duration: 240; easing.type: Easing.InOutSine }
            NumberAnimation { to: 8; duration: 220; easing.type: Easing.InOutSine }
          }
        }

        Rectangle {
          width: 2
          radius: 1
          anchors.verticalCenter: parent.verticalCenter
          property real animatedHeight: 10
          height: root.isRecording && !root.isPaused ? animatedHeight : 10
          color: flowIconRoot.barColor

          SequentialAnimation on animatedHeight {
            running: root.isRecording && !root.isPaused
            loops: Animation.Infinite
            NumberAnimation { to: 6; duration: 240; easing.type: Easing.InOutSine }
            NumberAnimation { to: 14; duration: 300; easing.type: Easing.InOutSine }
            NumberAnimation { to: 9; duration: 260; easing.type: Easing.InOutSine }
          }
        }

        Rectangle {
          width: 2
          radius: 1
          anchors.verticalCenter: parent.verticalCenter
          property real animatedHeight: 12
          height: root.isRecording && !root.isPaused ? animatedHeight : 12
          color: flowIconRoot.barColor

          SequentialAnimation on animatedHeight {
            running: root.isRecording && !root.isPaused
            loops: Animation.Infinite
            NumberAnimation { to: 14; duration: 260; easing.type: Easing.InOutSine }
            NumberAnimation { to: 5; duration: 280; easing.type: Easing.InOutSine }
            NumberAnimation { to: 11; duration: 220; easing.type: Easing.InOutSine }
          }
        }

        Rectangle {
          width: 2
          radius: 1
          anchors.verticalCenter: parent.verticalCenter
          property real animatedHeight: 13
          height: root.isRecording && !root.isPaused ? animatedHeight : 13
          color: flowIconRoot.barColor

          SequentialAnimation on animatedHeight {
            running: root.isRecording && !root.isPaused
            loops: Animation.Infinite
            NumberAnimation { to: 5; duration: 330; easing.type: Easing.InOutSine }
            NumberAnimation { to: 14; duration: 250; easing.type: Easing.InOutSine }
            NumberAnimation { to: 9; duration: 300; easing.type: Easing.InOutSine }
          }
        }

        Rectangle {
          width: 2
          radius: 1
          anchors.verticalCenter: parent.verticalCenter
          property real animatedHeight: 9
          height: root.isRecording && !root.isPaused ? animatedHeight : 9
          color: flowIconRoot.barColor

          SequentialAnimation on animatedHeight {
            running: root.isRecording && !root.isPaused
            loops: Animation.Infinite
            NumberAnimation { to: 13; duration: 270; easing.type: Easing.InOutSine }
            NumberAnimation { to: 5; duration: 310; easing.type: Easing.InOutSine }
            NumberAnimation { to: 10; duration: 260; easing.type: Easing.InOutSine }
          }
        }
      }
    }
  }
}

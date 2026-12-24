import QtQuick
import Quickshell.Io
import qs.Commons as Commons
import qs.Ui

Item {
  id: root

  property var bar: null
  required property string flowctlPath
  property string selectedModel: ""
  property string recordingModel: ""
  property bool selectionRetired: false
  property bool selectionUnavailable: false
  property string selectedProvider: ""
  property string toggleAction: "transcribe"
  property string audioSource: "default"
  property bool copyToClipboard: true
  property bool hudEnabled: true
  property string hudPosition: "bottom"
  property bool waveformEnabled: true
  property var audioOptions: [
    { value: "default", label: "System default" }
  ]
  property var hotkeys: ({
    toggle: "SUPER + ALT + V",
    toggle_submit: "SUPER + ALT + SHIFT + V",
    push_to_talk: "F6",
    pause: "SUPER + ALT + P",
    cancel: "SUPER + ALT + C"
  })
  property bool hotkeysInstalled: false
  property var hotkeyConflicts: []
  property var diagnosticChecks: []
  property string notice: ""
  property string audioTestResult: ""
  property string settingsPage: "overview"
  property var settingWriteQueue: []
  property int settingsRevision: 0
  readonly property bool preferencesSaving: settingsWriteProcess.running || root.settingWriteQueue.length > 0

  readonly property color foreground: Commons.Color.popups.text
  readonly property color mutedForeground: Qt.rgba(foreground.r, foreground.g, foreground.b, 0.68)
  readonly property string fontFamily: root.bar ? root.bar.fontFamily : Commons.Style.font.family

  required property var modelOptions

  readonly property var hotkeyDefinitions: [
    { id: "toggle", title: "Toggle dictation", description: "Press once to start, again to transcribe" },
    { id: "toggle_submit", title: "Dictate & submit", description: "Transcribe, type, and press Return" },
    { id: "push_to_talk", title: "Push to talk", description: "Hold to record, release to transcribe" },
    { id: "pause", title: "Pause / resume", description: "Pause or continue an active recording" },
    { id: "cancel", title: "Cancel recording", description: "Discard the active recording" }
  ]

  readonly property var settingsSections: [
    { id: "speech", title: "Speech & behavior", description: "Model, completion, and clipboard behavior" },
    { id: "shortcuts", title: "Keyboard shortcuts", description: "Set up global Hyprland shortcuts" },
    { id: "audio", title: "Audio & privacy", description: "Choose an input and understand data flow" },
    { id: "hud", title: "HUD & appearance", description: "Control the pill and waveform" },
    { id: "diagnostics", title: "Diagnostics", description: "Check dependencies and test your microphone" },
    { id: "about", title: "About Omarchy Flow", description: "Version, help, and reset options" }
  ]

  implicitWidth: Commons.Style.space(410)
  implicitHeight: settingsColumn.implicitHeight

  signal closeRequested()
  signal modelRequested(string modelId)
  signal refreshModelsRequested()

  function pageTitle() {
    if (root.settingsPage === "overview") return "Settings"
    for (var i = 0; i < root.settingsSections.length; i++) {
      if (root.settingsSections[i].id === root.settingsPage) return root.settingsSections[i].title
    }
    return "Settings"
  }

  function pageSubtitle() {
    if (root.settingsPage === "overview") return "Configure Flow for the way you work"
    for (var i = 0; i < root.settingsSections.length; i++) {
      if (root.settingsSections[i].id === root.settingsPage) return root.settingsSections[i].description
    }
    return "Configure Flow for the way you work"
  }

  function openPage(page) {
    root.settingsPage = page
    root.notice = ""
    root.audioTestResult = ""
    if (page === "audio") root.loadAudioSources()
    if (page === "shortcuts") root.loadHotkeyStatus()
    if (page === "diagnostics") root.runDiagnostics()
  }

  function goBack() {
    if (root.settingsPage === "overview") root.closeRequested()
    else {
      root.settingsPage = "overview"
      root.notice = ""
      root.audioTestResult = ""
    }
  }

  function applySettings(data) {
    if (!data || typeof data !== "object") return
    if (data.toggle_action) root.toggleAction = data.toggle_action
    if (data.audio_source) root.audioSource = data.audio_source
    if (data.copy_to_clipboard !== undefined) root.copyToClipboard = data.copy_to_clipboard === true
    if (data.hud_enabled !== undefined) root.hudEnabled = data.hud_enabled === true
    if (data.hud_position) root.hudPosition = data.hud_position
    if (data.waveform_enabled !== undefined) root.waveformEnabled = data.waveform_enabled === true
    if (data.hotkeys) root.hotkeys = data.hotkeys
  }

  function hotkeyValue(key) {
    return root.hotkeys && root.hotkeys[key] ? String(root.hotkeys[key]) : ""
  }

  function updateHotkey(key, value) {
    var updated = Object.assign({}, root.hotkeys)
    updated[key] = value
    root.hotkeys = updated
    root.notice = "Shortcut draft updated · apply to install it"
  }

  function setPreference(key, value) {
    root.settingsRevision++
    var command = [root.flowctlPath, "qml", "set-setting", key, String(value)]
    if (settingsWriteProcess.running || resetProcess.running || root.settingWriteQueue.length > 0) {
      // Coalesce repeated edits to the same preference while preserving the
      // order of changes to different preferences.
      for (var i = 0; i < root.settingWriteQueue.length; i++) {
        if (root.settingWriteQueue[i][3] === key) {
          root.settingWriteQueue[i] = command
          return
        }
      }
      root.settingWriteQueue.push(command)
      return
    }
    settingsWriteProcess.command = command
    settingsWriteProcess.running = true
  }

  function runNextSettingWrite() {
    if (settingsWriteProcess.running || resetProcess.running) return
    if (root.settingWriteQueue.length === 0) {
      root.reloadSettings()
      return
    }
    settingsWriteProcess.command = root.settingWriteQueue.shift()
    settingsWriteProcess.running = true
  }

  function setLocalPreference(key, value) {
    if (key === "toggle_action") root.toggleAction = value
    else if (key === "audio_source") root.audioSource = value
    else if (key === "hud_position") root.hudPosition = value
    else if (key === "copy_to_clipboard") root.copyToClipboard = value
    else if (key === "hud_enabled") root.hudEnabled = value
    else if (key === "waveform_enabled") root.waveformEnabled = value
    root.setPreference(key, value)
  }

  function defaultHotkeys() {
    return {
      toggle: "SUPER + ALT + V",
      toggle_submit: "SUPER + ALT + SHIFT + V",
      push_to_talk: "F6",
      pause: "SUPER + ALT + P",
      cancel: "SUPER + ALT + C"
    }
  }

  function resetHotkeyDraft() {
    root.hotkeys = root.defaultHotkeys()
    root.notice = "Recommended shortcuts loaded · apply to install them"
  }

  function applyHotkeys() {
    if (hotkeyApplyProcess.running) return
    root.notice = "Applying shortcuts and reloading Hyprland…"
    hotkeyApplyProcess.command = [root.flowctlPath, "qml", "apply-hotkeys", JSON.stringify(root.hotkeys)]
    hotkeyApplyProcess.running = true
  }

  function removeHotkeys() {
    if (hotkeyRemoveProcess.running) return
    root.notice = "Removing Flow shortcuts and reloading Hyprland…"
    hotkeyRemoveProcess.running = true
  }

  function loadAudioSources() {
    if (audioSourcesProcess.running) return
    audioSourcesProcess.running = true
  }

  function loadHotkeyStatus() {
    if (hotkeyStatusProcess.running) return
    hotkeyStatusProcess.running = true
  }

  function runDiagnostics() {
    if (doctorProcess.running) return
    doctorProcess.running = true
  }

  function runAudioTest() {
    if (audioTestProcess.running) return
    root.audioTestResult = "Testing microphone for half a second…"
    audioTestProcess.running = true
  }

  function resetPreferences() {
    if (resetProcess.running) return
    if (settingsWriteProcess.running || root.settingWriteQueue.length > 0) {
      root.notice = "Wait for pending preferences to finish saving"
      return
    }
    root.settingsRevision++
    resetProcess.running = true
  }

  function reloadSettings() {
    if (settingsProcess.running || settingsWriteProcess.running || resetProcess.running || root.settingWriteQueue.length > 0) return
    settingsProcess.revision = root.settingsRevision
    settingsProcess.running = true
  }

  function openKeybindings() {
    if (!keybindingsProcess.running) keybindingsProcess.running = true
  }

  function openProject() {
    if (!projectProcess.running) projectProcess.running = true
  }

  Process {
    id: settingsProcess
    property int revision: 0
    command: [root.flowctlPath, "qml", "settings"]
    running: true
    stdout: StdioCollector {
      id: settingsOutput
      waitForEnd: true
    }
    onExited: function(exitCode) {
      if (revision !== root.settingsRevision || settingsWriteProcess.running || resetProcess.running || root.settingWriteQueue.length > 0) {
        Qt.callLater(root.reloadSettings)
        return
      }
      if (exitCode !== 0 || !settingsOutput.text) return
      try {
        var raw = settingsOutput.text
        if (raw.length > 8192) raw = raw.slice(0, 8192)
        root.applySettings(JSON.parse(raw.trim()))
      } catch (e) {}
    }
    Component.onDestruction: if (running) running = false
  }
  Timer { interval: 5000; running: settingsProcess.running; onTriggered: settingsProcess.running = false }

  Process {
    id: settingsWriteProcess
    command: []
    stdout: StdioCollector { waitForEnd: true }
    stderr: StdioCollector { waitForEnd: true }
    onExited: function(exitCode) {
      if (exitCode === 0) root.notice = "Preference saved"
      else root.notice = "Could not save preference"
      Qt.callLater(root.runNextSettingWrite)
    }
    Component.onDestruction: if (running) running = false
  }
  Timer { interval: 5000; running: settingsWriteProcess.running; onTriggered: settingsWriteProcess.running = false }

  Process {
    id: audioSourcesProcess
    command: [root.flowctlPath, "qml", "list-audio-sources"]
    stdout: StdioCollector {
      id: audioSourcesOutput
      waitForEnd: true
    }
    onExited: function(exitCode) {
      if (exitCode !== 0 || !audioSourcesOutput.text) return
      try {
        var raw = audioSourcesOutput.text
        if (raw.length > 8192) raw = raw.slice(0, 8192)
        var sources = JSON.parse(raw.trim())
        if (!Array.isArray(sources)) return
        if (sources.length > 32) sources = sources.slice(0, 32)
        var mapped = []
        for (var i = 0; i < sources.length; i++) {
          var sid = String(sources[i].id)
          var sname = String(sources[i].name)
          if (sid.length > 256) sid = sid.slice(0, 256)
          if (sname.length > 256) sname = sname.slice(0, 256)
          mapped.push({ value: sid, label: sname })
        }
        if (mapped.length > 0) root.audioOptions = mapped
      } catch (e) {}
    }
    Component.onDestruction: if (running) running = false
  }
  Timer { interval: 5000; running: audioSourcesProcess.running; onTriggered: audioSourcesProcess.running = false }

  Process {
    id: hotkeyStatusProcess
    command: [root.flowctlPath, "qml", "hotkeys-status"]
    stdout: StdioCollector {
      id: hotkeyStatusOutput
      waitForEnd: true
    }
    onExited: function(exitCode) {
      if (exitCode !== 0 || !hotkeyStatusOutput.text) return
      try {
        var raw = hotkeyStatusOutput.text
        if (raw.length > 8192) raw = raw.slice(0, 8192)
        var status = JSON.parse(raw.trim())
        root.hotkeysInstalled = status.installed === true
        var conflicts = status.conflicts || []
        if (!Array.isArray(conflicts)) conflicts = []
        if (conflicts.length > 32) conflicts = conflicts.slice(0, 32)
        // Bound each entry's strings
        for (var i = 0; i < conflicts.length; i++) {
          if (conflicts[i].shortcut && String(conflicts[i].shortcut).length > 128) conflicts[i].shortcut = String(conflicts[i].shortcut).slice(0,128)
          if (conflicts[i].description && String(conflicts[i].description).length > 256) conflicts[i].description = String(conflicts[i].description).slice(0,256)
        }
        root.hotkeyConflicts = conflicts
        if (status.hotkeys) root.hotkeys = status.hotkeys
      } catch (e) {}
    }
    Component.onDestruction: if (running) running = false
  }
  Timer { interval: 5000; running: hotkeyStatusProcess.running; onTriggered: hotkeyStatusProcess.running = false }

  Process {
    id: hotkeyApplyProcess
    command: []
    stdout: StdioCollector {
      id: hotkeyApplyOutput
      waitForEnd: true
    }
    stderr: StdioCollector {
      id: hotkeyApplyError
      waitForEnd: true
    }
    onExited: function(exitCode) {
      if (exitCode === 0) {
        root.hotkeysInstalled = true
        root.notice = "Shortcuts applied · Hyprland reloaded"
        try {
          var raw = hotkeyApplyOutput.text
          if (raw.length > 8192) raw = raw.slice(0, 8192)
          var status = JSON.parse(raw.trim())
          if (status.hotkeys) root.hotkeys = status.hotkeys
          var conflicts = status.conflicts || []
          if (!Array.isArray(conflicts)) conflicts = []
          if (conflicts.length > 32) conflicts = conflicts.slice(0, 32)
          root.hotkeyConflicts = conflicts
        } catch (e) {}
      } else {
        var err = hotkeyApplyError.text
        if (err && err.length > 512) err = err.slice(0,512)
        root.notice = err ? "Could not apply shortcuts · check for conflicts" : "Could not apply shortcuts"
        root.loadHotkeyStatus()
      }
    }
    Component.onDestruction: if (running) running = false
  }
  Timer { interval: 25000; running: hotkeyApplyProcess.running; onTriggered: hotkeyApplyProcess.running = false }

  Process {
    id: hotkeyRemoveProcess
    command: [root.flowctlPath, "qml", "remove-hotkeys"]
    stdout: StdioCollector { waitForEnd: true }
    stderr: StdioCollector { waitForEnd: true }
    onExited: function(exitCode) {
      if (exitCode === 0) {
        root.hotkeysInstalled = false
        root.hotkeyConflicts = []
        root.notice = "Flow shortcuts removed · Hyprland reloaded"
      } else {
        root.notice = "Could not remove Flow shortcuts"
        root.loadHotkeyStatus()
      }
    }
    Component.onDestruction: if (running) running = false
  }
  Timer { interval: 25000; running: hotkeyRemoveProcess.running; onTriggered: hotkeyRemoveProcess.running = false }

  Process {
    id: doctorProcess
    command: [root.flowctlPath, "qml", "doctor"]
    stdout: StdioCollector {
      id: doctorOutput
      waitForEnd: true
    }
    onExited: function(exitCode) {
      if (exitCode !== 0 || !doctorOutput.text) return
      try {
        var raw = doctorOutput.text
        if (raw.length > 16384) raw = raw.slice(0, 16384)
        var report = JSON.parse(raw.trim())
        var checks = report.checks || []
        if (!Array.isArray(checks)) checks = []
        if (checks.length > 32) checks = checks.slice(0, 32)
        for (var i = 0; i < checks.length; i++) {
          if (checks[i].label && String(checks[i].label).length > 128) checks[i].label = String(checks[i].label).slice(0,128)
          if (checks[i].detail && String(checks[i].detail).length > 512) checks[i].detail = String(checks[i].detail).slice(0,512)
        }
        root.diagnosticChecks = checks
      } catch (e) {}
    }
    Component.onDestruction: if (running) running = false
  }
  Timer { interval: 25000; running: doctorProcess.running; onTriggered: doctorProcess.running = false }

  Process {
    id: audioTestProcess
    command: [root.flowctlPath, "qml", "test-audio"]
    stdout: StdioCollector {
      id: audioTestOutput
      waitForEnd: true
    }
    onExited: function(exitCode) {
      try {
        var raw = audioTestOutput.text
        if (raw && raw.length > 4096) raw = raw.slice(0,4096)
        var result = JSON.parse(raw.trim())
        var msg = result.message || (exitCode === 0 ? "Microphone capture works" : "Microphone capture failed")
        if (msg.length > 512) msg = msg.slice(0,512)
        root.audioTestResult = msg
      } catch (e) {
        root.audioTestResult = exitCode === 0 ? "Microphone capture works" : "Microphone capture failed"
      }
    }
    Component.onDestruction: if (running) running = false
  }
  Timer { interval: 8000; running: audioTestProcess.running; onTriggered: audioTestProcess.running = false }

  Process {
    id: resetProcess
    command: [root.flowctlPath, "qml", "reset-settings"]
    stdout: StdioCollector { waitForEnd: true }
    stderr: StdioCollector { waitForEnd: true }
    onExited: function(exitCode) {
      if (exitCode === 0) {
        root.notice = "Flow preferences restored"
      } else root.notice = "Could not reset preferences"
      Qt.callLater(root.runNextSettingWrite)
    }
    Component.onDestruction: if (running) running = false
  }
  Timer { interval: 8000; running: resetProcess.running; onTriggered: resetProcess.running = false }

  Process {
    id: keybindingsProcess
    command: ["omarchy", "menu", "keybindings"]
    Component.onDestruction: if (running) running = false
  }
  Timer { interval: 5000; running: keybindingsProcess.running; onTriggered: keybindingsProcess.running = false }

  Process {
    id: projectProcess
    command: ["xdg-open", "https://github.com/EF-Code/omarchy-flow"]
    Component.onDestruction: if (running) running = false
  }
  Timer { interval: 5000; running: projectProcess.running; onTriggered: projectProcess.running = false }

  Flickable {
    id: settingsFlickable
    anchors.fill: parent
    contentWidth: width
    contentHeight: settingsColumn.implicitHeight
    clip: true
    boundsBehavior: Flickable.StopAtBounds

    Column {
      id: settingsColumn
      width: settingsFlickable.width
      spacing: Commons.Style.space(8)

      Row {
        width: parent.width
        spacing: Commons.Style.space(8)

        Button {
          id: backButton
          text: "‹"
          foreground: root.foreground
          accent: Commons.Color.accent
          bordered: true
          onClicked: root.goBack()
        }

        Column {
          width: parent.width - backButton.width - parent.spacing
          anchors.verticalCenter: parent.verticalCenter
          spacing: Commons.Style.space(1)

          Text {
            text: root.pageTitle()
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.subtitle
            font.bold: true
            elide: Text.ElideRight
            textFormat: Text.PlainText
          }

          Text {
            width: parent.width
            text: root.pageSubtitle()
            color: root.mutedForeground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.caption
            elide: Text.ElideRight
            textFormat: Text.PlainText
          }
        }
      }

      PanelSeparator { foreground: root.foreground }

      Loader {
        id: pageLoader
        width: parent.width
        height: item ? item.implicitHeight : 0
        sourceComponent: root.settingsPage === "overview" ? overviewPage
          : root.settingsPage === "speech" ? speechPage
          : root.settingsPage === "shortcuts" ? shortcutsPage
          : root.settingsPage === "audio" ? audioPage
          : root.settingsPage === "hud" ? hudPage
          : root.settingsPage === "diagnostics" ? diagnosticsPage
          : aboutPage
      }

      Text {
        visible: root.notice !== ""
        width: parent.width
        text: root.notice
        color: root.mutedForeground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
      }
    }
  }

  Component {
    id: overviewPage

    Column {
      width: root.width
      spacing: Commons.Style.space(6)

      Text {
        width: parent.width
        text: "Everything Flow can configure lives here. Changes are saved for your user account."
        color: root.mutedForeground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
      }

      Repeater {
        model: root.settingsSections

        BorderSurface {
          required property var modelData
          width: root.width
          height: Commons.Style.space(58)
          radius: Commons.Style.cornerRadius
          color: overviewMouse.containsMouse
            ? Commons.Style.hoverFillFor(root.foreground, Commons.Color.accent)
            : "transparent"
          borderSpec: overviewMouse.containsMouse
            ? Commons.Border.controlSpec("hover-cursor", root.foreground, Commons.Color.accent)
            : Commons.Border.none()

          Row {
            anchors.fill: parent
            anchors.leftMargin: Commons.Style.space(10)
            anchors.rightMargin: Commons.Style.space(10)
            spacing: Commons.Style.space(10)

            Column {
              width: parent.width - arrow.width - parent.spacing
              anchors.verticalCenter: parent.verticalCenter
              spacing: Commons.Style.space(1)

              Text {
                width: parent.width
                text: modelData.title
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Commons.Style.font.body
                font.bold: true
                elide: Text.ElideRight
                textFormat: Text.PlainText
              }

              Text {
                width: parent.width
                text: modelData.description
                color: root.mutedForeground
                font.family: root.fontFamily
                font.pixelSize: Commons.Style.font.caption
                elide: Text.ElideRight
                textFormat: Text.PlainText
              }
            }

            Text {
              id: arrow
              text: "›"
              color: root.mutedForeground
              font.family: root.fontFamily
              font.pixelSize: Commons.Style.font.subtitle
              anchors.verticalCenter: parent.verticalCenter
              textFormat: Text.PlainText
            }
          }

          MouseArea {
            id: overviewMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: root.openPage(modelData.id)
          }
        }
      }
    }
  }

  Component {
    id: speechPage

    Column {
      width: root.width
      spacing: Commons.Style.space(8)

      Text {
        width: parent.width
        text: "Choose the model and what a toggle recording should do when you finish speaking."
        color: root.mutedForeground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
      }

      Text {
        text: "Default model"
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        font.bold: true
        textFormat: Text.PlainText
      }

      FlowDropdown {
        width: parent.width
        showLabel: false
        value: root.selectionRetired ? "Previous cloud model retired" : (root.selectionUnavailable ? "Model unavailable" : root.selectedModel || "Model unavailable")
        options: root.modelOptions
        foreground: root.foreground
        background: Commons.Color.popups.background
        popupBorder: Commons.Color.popups.border
        accent: Commons.Color.accent
        onChanged: root.modelRequested(value)
      }

      Button {
        width: parent.width
        text: "Refresh installed models"
        foreground: root.foreground
        accent: Commons.Color.accent
        bordered: true
        onClicked: root.refreshModelsRequested()
      }

      Text {
        width: parent.width
        visible: root.recordingModel !== ""
        text: "Changes apply to the next recording. Current audio uses " + root.recordingModel + "."
        color: root.mutedForeground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
      }

      Text {
        text: "Toggle completion"
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        font.bold: true
        textFormat: Text.PlainText
      }

      FlowDropdown {
        width: parent.width
        showLabel: false
        value: root.toggleAction
        options: [
          { value: "transcribe", label: "Type text only" },
          { value: "submit", label: "Type text and press Return" }
        ]
        foreground: root.foreground
        background: Commons.Color.popups.background
        popupBorder: Commons.Color.popups.border
        accent: Commons.Color.accent
        onChanged: root.setLocalPreference("toggle_action", value)
      }

      Toggle {
        width: parent.width
        label: "Copy transcript to clipboard"
        description: "Keep a sensitive clipboard copy in addition to typing it"
        checked: root.copyToClipboard
        foreground: root.foreground
        accent: Commons.Color.accent
        onClicked: root.setLocalPreference("copy_to_clipboard", !root.copyToClipboard)
      }

      BorderSurface {
        width: parent.width
        implicitHeight: speechInfo.implicitHeight + Commons.Style.space(16)
        radius: Commons.Style.cornerRadius
        color: "transparent"
        borderSpec: Commons.Border.controlSpec("normal", root.foreground, Commons.Color.accent)

        Column {
          id: speechInfo
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          anchors.leftMargin: Commons.Style.space(10)
          anchors.rightMargin: Commons.Style.space(10)
          spacing: Commons.Style.space(2)

          Text {
            text: "Privacy at a glance"
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.body
            font.bold: true
            textFormat: Text.PlainText
          }

          Text {
            width: parent.width
            text: root.selectionRetired ? "The previous cloud model is retired. Select Gemini Transcribe 1 or an installed local model to resume dictation."
              : root.selectionUnavailable ? "The saved model could not be validated. Choose a model explicitly."
              : !root.selectedModel ? "Model selection is not confirmed. Choose a model or wait for Flow to reconnect."
              : root.selectedProvider === "local"
              ? "The selected local model stays on your device. Audio is removed after transcription."
              : root.selectedProvider === "gemini"
              ? "The selected cloud model sends the recorded WAV to Google. Audio is removed locally after transcription."
              : "Model provider is not confirmed. Refresh installed models before recording."
            color: root.mutedForeground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.caption
            wrapMode: Text.WordWrap
            textFormat: Text.PlainText
          }
        }
      }
    }
  }

  Component {
    id: shortcutsPage

    Column {
      width: root.width
      spacing: Commons.Style.space(8)

      BorderSurface {
        width: parent.width
        implicitHeight: shortcutStatus.implicitHeight + Commons.Style.space(16)
        radius: Commons.Style.cornerRadius
        color: "transparent"
        borderSpec: Commons.Border.controlSpec("normal", root.foreground, Commons.Color.accent)

        Column {
          id: shortcutStatus
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          anchors.leftMargin: Commons.Style.space(10)
          anchors.rightMargin: Commons.Style.space(10)
          spacing: Commons.Style.space(2)

          Text {
            text: root.hotkeysInstalled ? "Flow shortcuts are active" : "Flow shortcuts are not installed"
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.body
            font.bold: true
            textFormat: Text.PlainText
          }

          Text {
            width: parent.width
            text: "Enter Hyprland syntax such as SUPER + ALT + V. Leave a field empty to disable that shortcut."
            color: root.mutedForeground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.caption
            wrapMode: Text.WordWrap
            textFormat: Text.PlainText
          }
        }
      }

      Repeater {
        model: root.hotkeyDefinitions

        BorderSurface {
          required property var modelData
          width: root.width
          implicitHeight: shortcutLabel.implicitHeight + Commons.Style.space(16)
          radius: Commons.Style.cornerRadius
          color: "transparent"
          borderSpec: Commons.Border.controlSpec("normal", root.foreground, Commons.Color.accent)

          Row {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: Commons.Style.space(10)
            anchors.rightMargin: Commons.Style.space(10)
            spacing: Commons.Style.space(8)

            Column {
              id: shortcutLabel
              width: parent.width - shortcutField.width - parent.spacing
              spacing: Commons.Style.space(1)
              anchors.verticalCenter: parent.verticalCenter

              Text {
                width: parent.width
                text: modelData.title
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Commons.Style.font.bodySmall
                font.bold: true
                elide: Text.ElideRight
                textFormat: Text.PlainText
              }

              Text {
                width: parent.width
                text: modelData.description
                color: root.mutedForeground
                font.family: root.fontFamily
                font.pixelSize: Commons.Style.font.caption
                elide: Text.ElideRight
                textFormat: Text.PlainText
              }
            }

            TextField {
              id: shortcutField
              width: Commons.Style.space(190)
              text: root.hotkeyValue(modelData.id)
              placeholderText: "Disabled"
              foreground: root.foreground
              accent: Commons.Color.accent
              font.family: root.fontFamily
              onEditingFinished: root.updateHotkey(modelData.id, text)
            }
          }
        }
      }

      Column {
        width: parent.width
        spacing: Commons.Style.space(3)
        visible: root.hotkeyConflicts.length > 0

        Text {
          text: "Existing bindings on these keys"
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Commons.Style.font.caption
          font.bold: true
          textFormat: Text.PlainText
        }

        Repeater {
          model: root.hotkeyConflicts

          Text {
            required property var modelData
            width: parent.width
            text: "• " + modelData.shortcut + " · " + modelData.description
            color: root.mutedForeground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.caption
            wrapMode: Text.WordWrap
            textFormat: Text.PlainText
            elide: Text.ElideRight
          }
        }
      }

      Button {
        width: parent.width
        text: "Apply shortcuts"
        foreground: root.foreground
        accent: Commons.Color.accent
        bordered: true
        enabled: !hotkeyApplyProcess.running
        onClicked: root.applyHotkeys()
      }

      Button {
        visible: root.hotkeysInstalled
        width: parent.width
        text: "Remove installed shortcuts"
        foreground: root.foreground
        accent: Commons.Color.accent
        bordered: true
        enabled: !hotkeyRemoveProcess.running
        onClicked: root.removeHotkeys()
      }

      Row {
        width: parent.width
        spacing: Commons.Style.space(6)

        Button {
          width: (parent.width - parent.spacing) / 2
          text: "Use recommended"
          foreground: root.foreground
          accent: Commons.Color.accent
          bordered: true
          onClicked: root.resetHotkeyDraft()
        }

        Button {
          width: (parent.width - parent.spacing) / 2
          text: "Show all shortcuts"
          foreground: root.foreground
          accent: Commons.Color.accent
          bordered: true
          onClicked: root.openKeybindings()
        }
      }

      Text {
        width: parent.width
        text: "Applying creates a managed block in your Hyprland bindings and leaves the rest of your configuration intact."
        color: root.mutedForeground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
      }
    }
  }

  Component {
    id: audioPage

    Column {
      width: root.width
      spacing: Commons.Style.space(8)

      Text {
        width: parent.width
        text: "Select the PipeWire/PulseAudio source Flow should record from."
        color: root.mutedForeground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
      }

      Text {
        text: "Input source"
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        font.bold: true
        textFormat: Text.PlainText
      }

      FlowDropdown {
        width: parent.width
        showLabel: false
        value: root.audioSource
        options: root.audioOptions
        foreground: root.foreground
        background: Commons.Color.popups.background
        popupBorder: Commons.Color.popups.border
        accent: Commons.Color.accent
        onChanged: root.setLocalPreference("audio_source", value)
      }

      Button {
        width: parent.width
        text: "Refresh input list"
        foreground: root.foreground
        accent: Commons.Color.accent
        bordered: true
        enabled: !audioSourcesProcess.running
        onClicked: root.loadAudioSources()
      }

      BorderSurface {
        width: parent.width
        implicitHeight: audioPrivacy.implicitHeight + Commons.Style.space(16)
        radius: Commons.Style.cornerRadius
        color: "transparent"
        borderSpec: Commons.Border.controlSpec("normal", root.foreground, Commons.Color.accent)

        Column {
          id: audioPrivacy
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          anchors.leftMargin: Commons.Style.space(10)
          anchors.rightMargin: Commons.Style.space(10)
          spacing: Commons.Style.space(3)

          Text {
            text: "How audio is handled"
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.body
            font.bold: true
            textFormat: Text.PlainText
          }

          Text {
            width: parent.width
            text: "Whisper transcribes locally. Gemini models upload the temporary WAV only for transcription. Flow deletes the recording when the operation ends."
            color: root.mutedForeground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.caption
            wrapMode: Text.WordWrap
            textFormat: Text.PlainText
          }
        }
      }
    }
  }

  Component {
    id: hudPage

    Column {
      width: root.width
      spacing: Commons.Style.space(8)

      Text {
        width: parent.width
        text: "Tune the floating status pill without changing the bar icon."
        color: root.mutedForeground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
      }

      Toggle {
        width: parent.width
        label: "Show transcription HUD"
        description: "Display the floating listening and transcription pill"
        checked: root.hudEnabled
        foreground: root.foreground
        accent: Commons.Color.accent
        onClicked: root.setLocalPreference("hud_enabled", !root.hudEnabled)
      }

      Text {
        text: "HUD position"
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        font.bold: true
        textFormat: Text.PlainText
      }

      FlowDropdown {
        width: parent.width
        showLabel: false
        value: root.hudPosition
        options: [
          { value: "bottom", label: "Bottom center" },
          { value: "top", label: "Top center" }
        ]
        foreground: root.foreground
        background: Commons.Color.popups.background
        popupBorder: Commons.Color.popups.border
        accent: Commons.Color.accent
        onChanged: root.setLocalPreference("hud_position", value)
      }

      Toggle {
        width: parent.width
        label: "Animated waveform"
        description: "Show the five-bar activity animation while listening"
        checked: root.waveformEnabled
        foreground: root.foreground
        accent: Commons.Color.accent
        onClicked: root.setLocalPreference("waveform_enabled", !root.waveformEnabled)
      }

      BorderSurface {
        width: parent.width
        implicitHeight: hudInfo.implicitHeight + Commons.Style.space(16)
        radius: Commons.Style.cornerRadius
        color: "transparent"
        borderSpec: Commons.Border.controlSpec("normal", root.foreground, Commons.Color.accent)

        Column {
          id: hudInfo
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          anchors.leftMargin: Commons.Style.space(10)
          anchors.rightMargin: Commons.Style.space(10)
          spacing: Commons.Style.space(2)

          Text {
            text: "Theme adaptive"
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.body
            font.bold: true
            textFormat: Text.PlainText
          }

          Text {
            width: parent.width
            text: "The pill and bar mark inherit Omarchy colors and typography from your current theme."
            color: root.mutedForeground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.caption
            wrapMode: Text.WordWrap
            textFormat: Text.PlainText
          }
        }
      }
    }
  }

  Component {
    id: diagnosticsPage

    Column {
      width: root.width
      spacing: Commons.Style.space(8)

      Text {
        width: parent.width
        text: "Flow checks the tools needed by the selected model and the current audio input."
        color: root.mutedForeground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
      }

      Column {
        width: parent.width
        spacing: Commons.Style.space(4)

        Repeater {
          model: root.diagnosticChecks

          BorderSurface {
            required property var modelData
            width: parent.width
            height: Commons.Style.space(42)
            radius: Commons.Style.cornerRadius
            color: "transparent"
            borderSpec: Commons.Border.controlSpec("normal", root.foreground, Commons.Color.accent)

            Row {
              anchors.fill: parent
              anchors.leftMargin: Commons.Style.space(10)
              anchors.rightMargin: Commons.Style.space(10)
              spacing: Commons.Style.space(8)

              Text {
                id: statusMark
                text: modelData.ok ? "✓" : "!"
                color: modelData.ok ? root.foreground : Commons.Color.accent
                font.family: root.fontFamily
                font.pixelSize: Commons.Style.font.body
                font.bold: true
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
              }

              Column {
                width: parent.width - statusMark.width - parent.spacing
                anchors.verticalCenter: parent.verticalCenter
                spacing: Commons.Style.space(1)

                Text {
                  width: parent.width
                  text: modelData.label
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Commons.Style.font.bodySmall
                  elide: Text.ElideRight
                  textFormat: Text.PlainText
                }

                Text {
                  width: parent.width
                  text: modelData.detail
                  color: root.mutedForeground
                  font.family: root.fontFamily
                  font.pixelSize: Commons.Style.font.caption
                  elide: Text.ElideRight
                  textFormat: Text.PlainText
                }
              }
            }

          }
        }
      }

      Text {
        visible: root.diagnosticChecks.length === 0
        width: parent.width
        text: "Running checks…"
        color: root.mutedForeground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        textFormat: Text.PlainText
      }

      Row {
        width: parent.width
        spacing: Commons.Style.space(6)

        Button {
          width: (parent.width - parent.spacing) / 2
          text: "Run checks"
          foreground: root.foreground
          accent: Commons.Color.accent
          bordered: true
          enabled: !doctorProcess.running
          onClicked: root.runDiagnostics()
        }

        Button {
          width: (parent.width - parent.spacing) / 2
          text: "Test microphone"
          foreground: root.foreground
          accent: Commons.Color.accent
          bordered: true
          enabled: !audioTestProcess.running
          onClicked: root.runAudioTest()
        }
      }

      Text {
        visible: root.audioTestResult !== ""
        width: parent.width
        text: root.audioTestResult
        color: root.mutedForeground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
      }
    }
  }

  Component {
    id: aboutPage

    Column {
      width: root.width
      spacing: Commons.Style.space(8)

      BorderSurface {
        width: parent.width
        implicitHeight: aboutInfo.implicitHeight + Commons.Style.space(16)
        radius: Commons.Style.cornerRadius
        color: "transparent"
        borderSpec: Commons.Border.controlSpec("normal", root.foreground, Commons.Color.accent)

        Column {
          id: aboutInfo
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          anchors.leftMargin: Commons.Style.space(10)
          anchors.rightMargin: Commons.Style.space(10)
          spacing: Commons.Style.space(3)

          Text {
            text: "Omarchy Flow 0.5.0"
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.subtitle
            font.bold: true
            textFormat: Text.PlainText
          }

          Text {
            width: parent.width
            text: "Voice dictation with local Whisper and Gemini transcription, designed for Omarchy."
            color: root.mutedForeground
            font.family: root.fontFamily
            font.pixelSize: Commons.Style.font.caption
            wrapMode: Text.WordWrap
            textFormat: Text.PlainText
          }
        }
      }

      Button {
        width: parent.width
        text: "Open project page"
        foreground: root.foreground
        accent: Commons.Color.accent
        bordered: true
        enabled: !projectProcess.running
        onClicked: root.openProject()
      }

      Button {
        width: parent.width
        text: "Reset Flow preferences"
        foreground: root.foreground
        accent: Commons.Color.accent
        bordered: true
        enabled: !resetProcess.running && !root.preferencesSaving
        onClicked: root.resetPreferences()
      }

      Text {
        width: parent.width
        text: "Resetting restores defaults for behavior, audio, HUD, and Flow shortcuts. It does not delete your API key or recordings from other applications."
        color: root.mutedForeground
        font.family: root.fontFamily
        font.pixelSize: Commons.Style.font.caption
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
      }
    }
  }
}

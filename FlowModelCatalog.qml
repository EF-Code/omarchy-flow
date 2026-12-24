import QtQuick
import Quickshell.Io

// Catalog availability describes choices, never the persisted model selection.
// The fallback permits an explicit local selection after a failed query.
Item {
  id: root
  required property string flowctlPath
  property bool ready: false
  property int attempts: 1
  property var models: [
    { id: "whisper-base.en", name: "Local Whisper (base.en)", title: "Local Whisper", shortName: "Whisper", desc: "base.en · Offline · Not confirmed", provider: "local" }
  ]
  readonly property var dropdownOptions: models.map(function(model) {
    return { value: model.id, label: model.name + (model.desc.indexOf("Not detected") !== -1 ? " · Not detected" : "") }
  })

  function find(modelId) {
    for (var i = 0; i < root.models.length; i++) {
      if (root.models[i].id === modelId) return root.models[i]
    }
    return null
  }

  function refresh() {
    if (catalogProcess.running) return
    root.attempts = 1
    catalogProcess.running = true
  }

  function accept(raw) {
    if (typeof raw !== "string" || raw.length > 16384) return false
    try {
      var parsed = JSON.parse(raw)
      if (!Array.isArray(parsed) || parsed.length < 1 || parsed.length > 32) return false
      var ids = []
      for (var i = 0; i < parsed.length; i++) {
        var model = parsed[i]
        if (!model || typeof model !== "object" || typeof model.id !== "string") return false
        if (!/^[a-z0-9][a-z0-9.-]{0,127}$/.test(model.id) || ids.indexOf(model.id) !== -1) return false
        if (model.provider !== "local" && model.provider !== "gemini") return false
        var fields = ["name", "title", "shortName", "desc"]
        for (var j = 0; j < fields.length; j++) {
          var value = model[fields[j]]
          if (typeof value !== "string" || value.length < 1 || value.length > 128) return false
        }
        ids.push(model.id)
      }
      if (parsed[0].id !== "whisper-base.en" || parsed[0].provider !== "local") return false
      root.models = parsed
      return true
    } catch (e) { return false }
  }

  Process {
    id: catalogProcess
    command: [root.flowctlPath, "qml", "list-models"]
    running: true
    stdout: StdioCollector { id: output; waitForEnd: true }
    onExited: function(exitCode) {
      root.ready = exitCode === 0 && root.accept(output.text)
    }
    Component.onDestruction: if (running) running = false
  }

  Timer {
    interval: 11000
    running: catalogProcess.running
    onTriggered: catalogProcess.running = false
  }

  Timer {
    interval: 3000
    running: !root.ready && !catalogProcess.running && root.attempts < 3
    onTriggered: { root.attempts++; catalogProcess.running = true }
  }
}

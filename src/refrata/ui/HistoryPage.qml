import QtQuick
import QtQuick.Controls
import "Utils.js" as U

// Everything ever played, newest first, by day. Kept until removed (settings.historyAll,
// refrata/history.py): search, pick up where you stopped, remove one entry or all.
ListView {
    id: page
    signal playPaths(var paths, int index)
    signal openUrl(string url)
    signal openMenu(string path, real x, real y)   // not "menu": in Main.qml that name is the app's menu
    signal notify(string text)

    readonly property var hmodel: settings.historyAll
    property bool confirmClear: false

    model: hmodel
    clip: true
    boundsBehavior: Flickable.StopAtBounds
    ScrollBar.vertical: ScrollBar {}
    spacing: 8
    leftMargin: 8
    rightMargin: 48
    bottomMargin: 120
    reuseItems: true
    cacheBuffer: 600

    function dayLabel(day) {
        if (!day) return qsTr("Sem data")
        var p = day.split("-")
        var d = new Date(+p[0], +p[1] - 1, +p[2])
        var now = new Date()
        var today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
        var diff = Math.round((today - d) / 86400000)
        if (diff === 0) return qsTr("Hoje")
        if (diff === 1) return qsTr("Ontem")
        var t = d.getFullYear() === now.getFullYear()
            ? d.toLocaleDateString(Qt.locale(), qsTr("dddd, d 'de' MMMM"))
            : d.toLocaleDateString(Qt.locale(), qsTr("d 'de' MMMM 'de' yyyy"))
        return t.charAt(0).toUpperCase() + t.slice(1)   // "segunda-feira" at the start of a heading
    }
    function clockOf(ts) { return new Date(ts * 1000).toLocaleTimeString(Qt.locale(), "HH:mm") }
    function hostOf(u) { var m = /^[a-z]+:\/\/([^\/?#]+)/i.exec(u); return m ? m[1] : u }
    function folderOf(p) { var s = p.replace(/\\/g, "/"); return s.substring(0, s.lastIndexOf("/")).replace(/\//g, "\\") }

    function open(h) {
        if (h.url) page.openUrl(h.path)
        else if (h.missing) page.notify(qsTr("Arquivo não encontrado. Ele foi movido ou o disco não está conectado."))
        else page.playPaths([h.path], 0)
    }

    Timer { id: clearTimeout; interval: 4000; onTriggered: page.confirmClear = false }

    header: Column {
        width: page.width - page.leftMargin - page.rightMargin
        topPadding: 36
        bottomPadding: 20
        spacing: 28

        PageHeader {
            width: parent.width
            eyebrow: qsTr("Histórico")
            title: qsTr("Assistidos")
            subtitle: page.hmodel.count > 0
                ? qsTr("%n item(ns), guardados para sempre neste computador.", "", page.hmodel.count)
                : qsTr("Tudo o que você assistir fica guardado aqui, com o ponto onde parou.")
            SearchField {
                id: search
                objectName: "historySearch"
                width: 300
                placeholder: qsTr("Buscar no histórico")
                onTextChanged: searchDelay.restart()
                Timer { id: searchDelay; interval: 180; onTriggered: page.hmodel.query = search.text }
            }
            PillButton {
                objectName: "historyClear"
                visible: settings.history.length > 0 || page.hmodel.count > 0
                text: page.confirmClear ? qsTr("Clique de novo para apagar tudo") : qsTr("Limpar histórico")
                icon: "delete"
                variant: page.confirmClear ? "accent" : "outline"
                h: 44
                onClicked: {
                    if (!page.confirmClear) { page.confirmClear = true; clearTimeout.restart(); return }
                    page.confirmClear = false
                    settings.clearHistory()
                    page.notify(qsTr("Histórico apagado"))
                }
            }
        }
    }

    // empty states: nothing played yet, or nothing found
    footer: Item {
        width: page.width - page.leftMargin - page.rightMargin
        height: page.count === 0 ? empty.height + 120 : 0
        visible: page.count === 0
        Column {
            id: empty
            anchors.horizontalCenter: parent.horizontalCenter
            y: 60
            spacing: 12
            width: Math.min(460, parent.width - 80)
            Rectangle {
                anchors.horizontalCenter: parent.horizontalCenter
                width: 72; height: 72; radius: 36; color: theme.accentSoft
                Icon { anchors.centerIn: parent; name: page.hmodel.query ? "search" : "history"; size: 28; color: theme.accent }
            }
            Text {
                width: parent.width; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap
                text: page.hmodel.query ? qsTr("Nada encontrado para “%1”").arg(page.hmodel.query) : qsTr("Nada assistido ainda")
                color: theme.text; font.family: theme.displayFont; font.pixelSize: 24; font.weight: Font.DemiBold
            }
            Text {
                width: parent.width; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap
                text: page.hmodel.query ? qsTr("A busca olha o nome e a pasta de tudo o que já foi reproduzido.")
                                        : qsTr("Abra um vídeo, uma música ou um link. Ele aparece aqui, com o ponto onde você parou.")
                color: theme.textDim; font.pixelSize: 14
            }
        }
    }

    section.property: "day"
    section.criteria: ViewSection.FullString
    section.delegate: Item {
        required property string section
        width: page.width - page.leftMargin - page.rightMargin
        height: 52
        Text {
            anchors.bottom: parent.bottom; anchors.bottomMargin: 10
            x: 4
            text: page.dayLabel(parent.section)
            color: theme.text; font.family: theme.displayFont
            font.pixelSize: 20; font.weight: Font.DemiBold
        }
    }

    delegate: Rectangle {
        id: row
        required property var modelData
        required property int index
        readonly property var h: modelData
        readonly property var info: { library.revision; return h.url ? ({}) : library.info(h.path) }
        readonly property bool audio: info.kind ? info.kind === "audio" : /\.(mp3|flac|wav|m4a|aac|ogg|opus|wma|alac|aiff|ape|mid|midi|amr)$/i.test(h.path)
        readonly property real progress: !h.done && h.len > 0 && h.pos > 0 ? h.pos / h.len : 0
        objectName: "historyRow" + index
        width: page.width - page.leftMargin - page.rightMargin
        height: 88
        radius: 22
        readonly property bool hovered: ra.containsMouse || rm.containsMouse || mm.containsMouse
        color: hovered ? theme.surface2 : theme.surface
        border.width: 1; border.color: theme.stroke
        Behavior on color { ColorAnimation { duration: 120; easing.type: Easing.OutCubic } }

        // picture (or what kind of thing it is)
        Item {
            id: thumbBox
            x: 10; anchors.verticalCenter: parent.verticalCenter
            width: 120; height: 68
            opacity: row.h.missing ? 0.45 : 1
            Rectangle {
                anchors.fill: parent; radius: 14
                color: theme.surface2; border.width: 1; border.color: theme.stroke
                Icon {
                    anchors.centerIn: parent
                    name: row.h.url ? "globe" : (row.audio ? "music" : "film")
                    size: 22; color: theme.textFaint
                    visible: img.status !== Image.Ready
                }
            }
            RoundedImage { id: img; anchors.fill: parent; radius: 14; source: row.info.thumb || ""; sourceWidth: 240 }
            Rectangle {
                visible: row.progress > 0
                anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
                anchors.margins: 7
                height: 3; radius: 1.5
                color: Qt.rgba(1, 1, 1, 0.35)
                Rectangle { width: parent.width * row.progress; height: parent.height; radius: 1.5; color: theme.accent }
            }
        }

        Column {
            anchors.left: thumbBox.right; anchors.leftMargin: 18
            anchors.right: stateRow.left; anchors.rightMargin: 18
            anchors.verticalCenter: parent.verticalCenter
            spacing: 4
            Text {
                width: parent.width
                text: row.h.title || U.baseName(row.h.path)
                color: row.h.missing ? theme.textDim : theme.text
                font.pixelSize: 15; font.weight: Font.DemiBold
                elide: Text.ElideRight
            }
            Text {
                width: parent.width
                text: [page.clockOf(row.h.time),
                       row.h.url ? page.hostOf(row.h.path) : page.folderOf(row.h.path),
                       row.h.plays > 1 ? qsTr("%n vez(es)", "", row.h.plays) : ""].filter(function (x) { return x }).join("  ·  ")
                color: theme.textDim; font.pixelSize: 13
                elide: Text.ElideMiddle
            }
        }

        // where it stands: watched, stopped at, or gone from the disk
        Row {
            id: stateRow
            anchors.right: actions.left; anchors.rightMargin: 14
            anchors.verticalCenter: parent.verticalCenter
            spacing: 8
            Icon {
                anchors.verticalCenter: parent.verticalCenter
                visible: row.h.done || row.h.missing
                name: row.h.missing ? "info" : "check"
                size: 14
                color: row.h.missing ? theme.textFaint : theme.accent
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: row.h.missing ? qsTr("Arquivo não encontrado")
                    : row.progress > 0 ? qsTr("Parou em %1 de %2").arg(U.time(row.h.pos)).arg(U.time(row.h.len))
                    : row.h.done ? qsTr("Assistido")
                    : row.h.len > 0 ? U.time(row.h.len) : ""
                color: row.h.missing ? theme.textFaint : (row.h.done && !row.progress ? theme.accent : theme.textDim)
                font.pixelSize: 13
                font.features: { "tnum": 1 }
            }
        }

        Row {
            id: actions
            anchors.right: parent.right; anchors.rightMargin: 14
            anchors.verticalCenter: parent.verticalCenter
            spacing: 4
            opacity: row.hovered ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: 120; easing.type: Easing.OutCubic } }
            Rectangle {
                objectName: "historyMore"
                visible: !row.h.url
                width: 36; height: 36; radius: 18
                color: mm.containsMouse ? theme.surface3 : "transparent"
                Icon { anchors.centerIn: parent; name: "more"; size: 16; color: theme.textDim }
                MouseArea {
                    id: mm; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    onClicked: (m) => { var p = mapToItem(null, m.x, m.y); page.openMenu(row.h.path, p.x, p.y) }
                }
                Tip { text: qsTr("Mais opções"); shown: mm.containsMouse }
            }
            Rectangle {
                objectName: "historyRemove"
                width: 36; height: 36; radius: 18
                color: rm.containsMouse ? theme.surface3 : "transparent"
                Icon { anchors.centerIn: parent; name: "close"; size: 14; color: theme.textDim }
                MouseArea {
                    id: rm; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    onClicked: settings.removeHistory(row.h.path)
                }
                Tip { text: qsTr("Remover do histórico"); shown: rm.containsMouse }
            }
        }

        MouseArea {
            id: ra
            anchors.fill: parent
            z: -1
            hoverEnabled: true
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            cursorShape: Qt.PointingHandCursor
            onClicked: (m) => {
                if (m.button === Qt.RightButton && !row.h.url) {
                    var p = mapToItem(null, m.x, m.y)
                    page.openMenu(row.h.path, p.x, p.y)
                } else if (m.button === Qt.LeftButton) page.open(row.h)
            }
        }
    }
}

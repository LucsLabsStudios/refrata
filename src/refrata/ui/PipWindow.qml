import QtQuick
import QtQuick.Window
import QtMultimedia
import "Utils.js" as U

// Picture-in-picture: a small always-on-top window showing what the main player is playing
// (same player, a second video sink, so nothing restarts). Drag to move, drag an edge to
// resize, double-click or ⤡ to go back to the app. The mouse wheel sets the volume anywhere on
// it (over the speed button: the speed); the controls grow with the window: play and the time
// line always, then ±10 s, the volume slider, previous and next.
Window {
    id: pip
    objectName: "pipWindow"
    flags: Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
    // a top-level window of its own: declared inside Main.qml it would be owned by the main window,
    // and Windows hides owned windows when their owner is minimised (the PiP flashed and vanished)
    transientParent: null
    color: "black"
    title: player.title ? player.title + "  —  Refrata" : "Refrata"
    minimumWidth: 240; minimumHeight: 135

    signal backRequested()      // ⤡ / double-click / Esc: show the app again
    signal closeRequested()     // ✕: leave PiP and pause

    readonly property real aspect: player.videoWidth > 0 && player.videoHeight > 0
                                   ? player.videoWidth / player.videoHeight : 16 / 9
    property bool attached: false
    readonly property bool awake: hover.hovered || !player.playing || osdTimer.running || wheelTimer.running || seekArea.pressed
    // room for the bottom row (time, speed, volume)? Without it, what the wheel and keys change is
    // shown in a small sign instead: never both
    readonly property bool roomy: width >= 380 && height >= 200
    Timer { id: wheelTimer; interval: 1200 }
    readonly property string volIcon: player.muted || player.volume === 0 ? "mute"
                                     : player.volume < 34 ? "vol1" : player.volume < 67 ? "vol2" : "volume"
    readonly property var rates: [0.5, 0.75, 1, 1.25, 1.5, 2]
    function rateText(r) { return r.toFixed(2).replace(/\.?0+$/, "") }

    // a small sign in the middle for the volume the wheel and the keys change (small PiP only)
    property string osdIcon: ""
    property string osdText: ""
    property real osdLevel: -1
    function osd(icon, text, level) {
        wheelTimer.restart()
        if (roomy) return          // the slider / the speed button show it already
        osdIcon = icon; osdText = text; osdLevel = level; osdTimer.restart()
    }
    Timer { id: osdTimer; interval: 1100 }
    function volumeBy(d) {
        player.volume = Math.max(0, Math.min(150, player.volume + d))
        osd(pip.volIcon, qsTr("Volume %1%").arg(player.volume), player.volume / 150)
    }
    function rateBy(d) {
        player.rate = Math.max(0.25, Math.min(4, Math.round((player.rate + d) * 100) / 100))
        wheelTimer.restart()      // the speed button shows the new value itself
    }
    function nextRate() {
        var i = rates.findIndex(function (r) { return r > player.rate + 0.001 })
        player.rate = i < 0 ? rates[0] : rates[i]
        wheelTimer.restart()
    }

    function place() {
        var w = Math.round(Math.max(320, Math.min(480, Screen.desktopAvailableWidth * 0.26)))
        var h = Math.round(w / Math.max(0.5, Math.min(aspect, 3)))
        width = w; height = h
        x = Screen.virtualX + Screen.desktopAvailableWidth - w - 24
        y = Screen.virtualY + Screen.desktopAvailableHeight - h - 24
    }

    onVisibleChanged: {
        if (visible && !attached) { player.addSink(out.videoSink); attached = true }
        else if (!visible && attached) { player.removeSink(out.videoSink); attached = false }
    }
    Component.onDestruction: if (attached) player.removeSink(out.videoSink)
    // Alt+F4 on the small window: same as ✕
    onClosing: (close) => { close.accepted = false; pip.closeRequested() }

    VideoPipeline {
        id: out
        objectName: "pipVideo"
        outputName: "pipVideoOutput"
        anchors.fill: parent
        fillMode: VideoOutput.PreserveAspectFit
        visible: !player.isAudio
        // HDR tone mapping and the boosts; smooth motion stays with the main picture
        hdr: player.videoHdr === "pq" ? 1 : player.videoHdr === "hlg" ? 2 : 0
        srcPeak: player.videoPeak
        scene: player.hdrScene
        measure: settings.hdrDynamic
        light: settings.lightBoost / 100
        detail: settings.detailBoost / 100
    }

    // music, or a link still opening: the cover / the title instead of a black box
    Image {
        anchors.fill: parent
        visible: player.isAudio
        fillMode: Image.PreserveAspectCrop
        source: { library.revision; return player.artwork || library.thumbFor(player.currentPath) }
        asynchronous: true
    }
    Text {
        anchors.centerIn: parent
        width: parent.width - 32
        visible: player.state === "loading" || (player.isAudio && !player.artwork)
        horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
        text: player.resolving ? qsTr("Abrindo o link…") : player.title
        color: "white"; font.pixelSize: 15; font.weight: Font.DemiBold
    }

    HoverHandler { id: hover }

    // move: drag anywhere; resize: drag within 8 px of an edge
    MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        readonly property int grip: 8
        function edges(m) {
            var e = 0
            if (m.x < grip) e |= Qt.LeftEdge
            if (m.x > width - grip) e |= Qt.RightEdge
            if (m.y < grip) e |= Qt.TopEdge
            if (m.y > height - grip) e |= Qt.BottomEdge
            return e
        }
        cursorShape: {
            var e = edges({ x: mouseX, y: mouseY })
            if (e === (Qt.LeftEdge | Qt.TopEdge) || e === (Qt.RightEdge | Qt.BottomEdge)) return Qt.SizeFDiagCursor
            if (e === (Qt.RightEdge | Qt.TopEdge) || e === (Qt.LeftEdge | Qt.BottomEdge)) return Qt.SizeBDiagCursor
            if (e & (Qt.LeftEdge | Qt.RightEdge)) return Qt.SizeHorCursor
            if (e & (Qt.TopEdge | Qt.BottomEdge)) return Qt.SizeVerCursor
            return Qt.ArrowCursor
        }
        onPressed: (m) => {
            var e = edges(m)
            if (e) pip.startSystemResize(e)
            else pip.startSystemMove()
        }
        onDoubleClicked: pip.backRequested()
    }

    // the wheel, anywhere on the window: the volume (5 % a notch; a touchpad's small steps add up)
    WheelHandler {
        id: wheel
        acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
        property real acc: 0
        onWheel: (ev) => {
            acc += ev.angleDelta.y
            while (Math.abs(acc) >= 120) { pip.volumeBy(acc > 0 ? 5 : -5); acc -= acc > 0 ? 120 : -120 }
        }
    }

    // the speed: a click steps through the usual speeds, the wheel over it fine-tunes
    component SpeedButton: PillButton {
        variant: "glass"; onMedia: true; h: 26; fontSize: 12
        text: pip.rateText(player.rate) + "×"
        checked: Math.abs(player.rate - 1) > 0.001
        onClicked: pip.nextRate()
        WheelHandler {
            acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
            property real acc: 0
            onWheel: (ev) => {
                acc += ev.angleDelta.y
                while (Math.abs(acc) >= 120) { pip.rateBy(acc > 0 ? 0.25 : -0.25); acc -= acc > 0 ? 120 : -120 }
            }
        }
        HoverHandler { id: speedHover }
        Tip { text: qsTr("Velocidade %1×").arg(pip.rateText(player.rate)); shown: speedHover.hovered }
    }

    // ---------------------------------------------------------------- controls
    // The same language as the full player: the picture dims evenly under the mouse, the buttons
    // are frosted glass over it (the 10 s arrows, the play glyph that turns into pause).
    Item {
        id: shade
        anchors.fill: parent
        opacity: pip.awake ? 1 : 0
        visible: opacity > 0.01
        Behavior on opacity { NumberAnimation { duration: 240; easing.type: Easing.OutCubic } }

        Rectangle {
            anchors.fill: parent
            gradient: Gradient {
                GradientStop { position: 0; color: Qt.rgba(0, 0, 0, 0.58) }
                GradientStop { position: 0.28; color: Qt.rgba(0, 0, 0, 0.3) }
                GradientStop { position: 0.62; color: Qt.rgba(0, 0, 0, 0.3) }
                GradientStop { position: 1; color: Qt.rgba(0, 0, 0, 0.72) }
            }
        }

        Text {
            anchors.left: parent.left; anchors.right: topRow.left; anchors.top: parent.top
            anchors.leftMargin: 14; anchors.rightMargin: 8; anchors.topMargin: 15
            visible: pip.roomy
            text: player.title
            color: Qt.rgba(1, 1, 1, 0.92); font.pixelSize: 12; font.weight: Font.DemiBold
            elide: Text.ElideRight
        }
        SpeedButton {
            objectName: "pipSpeedSmall"
            anchors.left: parent.left; anchors.leftMargin: 10
            anchors.verticalCenter: topRow.verticalCenter
            visible: !pip.roomy
        }
        Row {
            id: topRow
            anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 6
            spacing: 2
            IconButton { objectName: "pipBack"; icon: "pipexit"; onMedia: true; size: 36; iconSize: 14; tip: qsTr("Voltar ao app"); onClicked: pip.backRequested() }
            IconButton { objectName: "pipClose"; icon: "close"; onMedia: true; size: 36; iconSize: 14; tip: qsTr("Fechar"); onClicked: pip.closeRequested() }
        }

        // the middle: sized from the window, so a small PiP gets small buttons, a large one larger
        Row {
            id: centerRow
            readonly property real playSize: Math.round(Math.max(46, Math.min(68, pip.width * 0.12)))
            readonly property real skipSize: Math.round(playSize * 0.74)
            anchors.centerIn: parent
            anchors.verticalCenterOffset: pip.roomy ? -10 : -6
            spacing: Math.round(playSize * 0.42)
            // a small PiP shows the volume sign where these are, for a moment
            opacity: osdTimer.running && !pip.roomy ? 0 : 1
            scale: osdTimer.running && !pip.roomy ? 0.92 : 1
            Behavior on opacity { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
            Behavior on scale { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }
            IconButton { objectName: "pipPrev"; anchors.verticalCenter: parent.verticalCenter; icon: "prev"; onMedia: true; size: 34; iconSize: 14; visible: pip.width >= 460 && player.queueCount > 1; tip: qsTr("Anterior (P)"); onClicked: player.previous() }
            SkipButton { objectName: "pipBack10"; anchors.verticalCenter: parent.verticalCenter; size: centerRow.skipSize; backdrop: out; visible: pip.width >= 300; onClicked: player.skip(-10000) }
            GlassPanel {
                objectName: "pipPlay"
                signal clicked()
                onClicked: player.togglePlay()
                anchors.verticalCenter: parent.verticalCenter
                width: centerRow.playSize; height: width
                backdrop: out
                tint: playMa.containsMouse ? Qt.rgba(1, 1, 1, 0.22) : Qt.rgba(0.1, 0.1, 0.12, 0.35)
                scale: playMa.pressed ? 0.92 : 1
                Behavior on scale { NumberAnimation { duration: 140; easing.type: Easing.OutCubic } }
                PlayGlyph { anchors.centerIn: parent; anchors.horizontalCenterOffset: player.playing ? 0 : 2; size: centerRow.playSize * 0.38; playing: player.playing }
                MouseArea { id: playMa; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: parent.clicked() }
                Tip { text: player.playing ? qsTr("Pausar") : qsTr("Reproduzir"); shown: playMa.containsMouse }
            }
            SkipButton { objectName: "pipFwd10"; anchors.verticalCenter: parent.verticalCenter; forward: true; size: centerRow.skipSize; backdrop: out; visible: pip.width >= 300; onClicked: player.skip(10000) }
            IconButton { objectName: "pipNext"; anchors.verticalCenter: parent.verticalCenter; icon: "next"; onMedia: true; size: 34; iconSize: 14; visible: pip.width >= 460 && player.queueCount > 1; tip: qsTr("Próximo (N)"); onClicked: player.next() }
        }

        // the bottom: the time line (thicker under the mouse, drag to seek), then time, speed, volume
        Item {
            id: bottom
            anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
            anchors.leftMargin: 14; anchors.rightMargin: 14; anchors.bottomMargin: pip.roomy ? 8 : 6
            height: pip.roomy ? 50 : 16

            Item {
                id: line
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                height: 16
                visible: player.length > 0
                readonly property real shownFrac: seekArea.pressed ? seekArea.frac
                                                : Math.max(0, Math.min(1, player.time / Math.max(1, player.length)))
                readonly property bool hot: seekArea.containsMouse || seekArea.pressed
                Rectangle {
                    anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    height: line.hot ? 6 : 4; radius: height / 2
                    color: Qt.rgba(1, 1, 1, 0.22)
                    Behavior on height { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
                    Rectangle { height: parent.height; radius: parent.radius; color: theme.accent; width: Math.max(parent.height, parent.width * line.shownFrac) }
                }
                Rectangle {
                    width: 12; height: 12; radius: 6; color: "white"
                    x: line.width * line.shownFrac - 6; anchors.verticalCenter: parent.verticalCenter
                    scale: line.hot ? 1 : 0
                    Behavior on scale { NumberAnimation { duration: 220; easing.type: Easing.OutBack } }
                }
                MouseArea {
                    id: seekArea
                    objectName: "pipSeek"
                    anchors.fill: parent; anchors.topMargin: -4; anchors.bottomMargin: -4
                    hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    property real frac: 0
                    function at(m) { frac = Math.max(0, Math.min(1, m.x / width)) }
                    onPressed: (m) => at(m)
                    onPositionChanged: (m) => { if (pressed) at(m) }
                    onReleased: player.seek(Math.round(player.length * frac))
                }
            }

            Item {
                anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
                height: 30
                visible: pip.roomy
                Text {
                    objectName: "pipTime"
                    anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter
                    visible: player.length > 0
                    text: U.time(seekArea.pressed ? player.length * seekArea.frac : player.time) + " / " + U.time(player.length)
                    color: Qt.rgba(1, 1, 1, 0.88); font.pixelSize: 12; font.weight: Font.Medium; font.features: { "tnum": 1 }
                }
                Row {
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    spacing: 6
                    SpeedButton { objectName: "pipSpeed"; anchors.verticalCenter: parent.verticalCenter }
                    // the volume: the icon mutes, the slider shows and sets the level (the wheel moves it)
                    Row {
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 0
                        IconButton {
                            objectName: "pipMute"
                            anchors.verticalCenter: parent.verticalCenter
                            icon: pip.volIcon; onMedia: true; size: 30; iconSize: 14
                            tip: player.muted ? qsTr("Sem som") : qsTr("Silenciar")
                            onClicked: { player.toggleMute(); pip.osd(pip.volIcon, player.muted ? qsTr("Sem som") : qsTr("Volume %1%").arg(player.volume), player.muted ? 0 : player.volume / 150) }
                        }
                        MiniSlider {
                            objectName: "pipVolume"
                            anchors.verticalCenter: parent.verticalCenter
                            width: 72
                            from: 0; to: 150; mark: 100; onMedia: true
                            value: player.muted ? 0 : player.volume
                            onMoved: (v) => player.volume = Math.round(v)
                        }
                    }
                }
            }
        }
    }

    // what the wheel or a key just changed
    Rectangle {
        objectName: "pipOsd"
        // in the middle, where the buttons were (they step aside while it shows)
        anchors.centerIn: parent
        anchors.verticalCenterOffset: -6
        opacity: osdTimer.running && !pip.roomy ? 1 : 0
        scale: osdTimer.running && !pip.roomy ? 1 : 0.92
        Behavior on scale { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }
        Behavior on opacity { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
        width: osdRow.width + 28; height: 34; radius: 17
        color: Qt.rgba(0, 0, 0, 0.62); border.width: 1; border.color: Qt.rgba(1, 1, 1, 0.12)
        Row {
            id: osdRow
            anchors.centerIn: parent
            spacing: 8
            Icon { anchors.verticalCenter: parent.verticalCenter; name: pip.osdIcon; size: 14; color: "white" }
            Text { anchors.verticalCenter: parent.verticalCenter; text: pip.osdText; color: "white"; font.pixelSize: 12; font.weight: Font.DemiBold; font.features: { "tnum": 1 } }
            Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                visible: pip.osdLevel >= 0 && pip.width >= 280
                width: 54; height: 4; radius: 2; color: Qt.rgba(1, 1, 1, 0.25)
                Rectangle { height: parent.height; radius: 2; color: theme.accent; width: parent.width * Math.max(0, Math.min(1, pip.osdLevel)) }
            }
        }
    }

    Shortcut { sequence: keys.map.playPause; onActivated: player.togglePlay() }
    Shortcut { sequence: keys.map.back10; onActivated: player.skip(-10000) }
    Shortcut { sequence: keys.map.fwd10; onActivated: player.skip(10000) }
    Shortcut { sequence: keys.map.volUp; onActivated: pip.volumeBy(5) }
    Shortcut { sequence: keys.map.volDown; onActivated: pip.volumeBy(-5) }
    Shortcut { sequence: keys.map.mute; onActivated: { player.toggleMute(); pip.osd(pip.volIcon, player.muted ? qsTr("Sem som") : qsTr("Volume %1%").arg(player.volume), player.muted ? 0 : player.volume / 150) } }
    Shortcut { sequence: keys.map.faster; onActivated: pip.rateBy(0.25) }
    Shortcut { sequence: keys.map.slower; onActivated: pip.rateBy(-0.25) }
    Shortcut { sequence: keys.map.normalSpeed; onActivated: { player.rate = 1; wheelTimer.restart() } }
    Shortcut { sequence: keys.map.next; onActivated: player.next() }
    Shortcut { sequence: keys.map.prev; onActivated: player.previous() }
    Shortcut { sequence: "Esc"; onActivated: pip.backRequested() }
}

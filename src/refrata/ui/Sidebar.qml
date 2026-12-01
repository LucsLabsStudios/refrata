import QtQuick

// Floating pill navigation rail.
Item {
    id: root
    property int current: 0
    signal navigate(int index)
    signal openFiles()
    signal aboutRequested()
    width: 96

    // `page` is the page's number in Main.qml (settings is 5, at the bottom; history came after it)
    readonly property var items: [
        { icon: "home", tip: qsTr("Início"), page: 0 },
        { icon: "video", tip: qsTr("Vídeos"), page: 1 },
        { icon: "music", tip: qsTr("Músicas"), page: 2 },
        { icon: "queue", tip: qsTr("A seguir"), page: 3 },
        { icon: "history", tip: qsTr("Histórico"), page: 6 },
        { icon: "globe", tip: qsTr("Streams de rede"), page: 4 },
    ]
    readonly property int slot: {
        for (var i = 0; i < items.length; i++) if (items[i].page === current) return i
        return -1
    }

    // logo (LucsLabs prism) — click opens the About card
    Image {
        id: logo
        objectName: "brandLogo"
        width: 52; height: 52
        anchors.horizontalCenter: parent.horizontalCenter
        y: 20
        source: assetsUrl + "brand/icon-256.png"
        sourceSize: Qt.size(104, 104)
        smooth: true; mipmap: true
        scale: lma.pressed ? 0.92 : (lma.containsMouse ? 1.06 : 1)
        Behavior on scale { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
        MouseArea { id: lma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: root.aboutRequested() }
        Tip { text: "Refrata · LucsLabs Studios"; shown: lma.containsMouse; anchors.horizontalCenter: undefined; x: parent.width + 14; y: (parent.height - height) / 2 }
    }

    Rectangle {
        id: pill
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.verticalCenter: parent.verticalCenter
        width: 64
        height: col.height + 20
        radius: 32
        color: theme.surface
        border.width: 1
        border.color: theme.stroke

        Rectangle {
            id: sel
            width: 48; height: 48; radius: 24
            x: 8
            y: 10 + Math.max(0, root.slot) * (48 + 8)
            visible: root.slot >= 0
            color: theme.inverse
            Behavior on y { NumberAnimation { duration: 280; easing.type: Easing.OutCubic } }
        }
        Column {
            id: col
            x: 8; y: 10
            spacing: 8
            Repeater {
                model: root.items
                Item {
                    objectName: "nav" + modelData.page
                    width: 48; height: 48
                    Rectangle {
                        anchors.fill: parent; radius: 24
                        color: ma.containsMouse && root.current !== modelData.page ? (theme.dark ? Qt.rgba(1, 1, 1, 0.06) : Qt.rgba(0, 0, 0, 0.05)) : "transparent"
                    }
                    Icon {
                        anchors.centerIn: parent
                        name: modelData.icon
                        size: 18
                        color: root.current === modelData.page ? theme.inverseText : theme.textDim
                        Behavior on color { ColorAnimation { duration: 200; easing.type: Easing.OutCubic } }
                    }
                    MouseArea { id: ma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: root.navigate(modelData.page) }
                    Tip { text: modelData.tip; shown: ma.containsMouse; anchors.horizontalCenter: undefined; x: parent.width + 14; y: (parent.height - height) / 2 }
                }
            }
        }
    }

    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 22
        spacing: 10
        Item {
            objectName: "navOpen"
            width: 48; height: 48
            Rectangle { anchors.fill: parent; radius: 24; color: theme.accent; scale: oma.pressed ? 0.92 : 1; Behavior on scale { NumberAnimation { duration: 100; easing.type: Easing.OutCubic } } }
            Icon { anchors.centerIn: parent; name: "add"; size: 18; color: theme.onAccent }
            MouseArea { id: oma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: root.openFiles() }
            Tip { text: qsTr("Abrir arquivos"); shown: oma.containsMouse; anchors.horizontalCenter: undefined; x: parent.width + 14; y: (parent.height - height) / 2 }
        }
        Item {
            objectName: "nav5"
            width: 48; height: 48
            Rectangle { anchors.fill: parent; radius: 24; color: root.current === 5 ? theme.inverse : (sma.containsMouse ? theme.surface2 : theme.surface); border.width: 1; border.color: theme.stroke }
            Icon { anchors.centerIn: parent; name: "settings"; size: 18; color: root.current === 5 ? theme.inverseText : theme.textDim }
            MouseArea { id: sma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: root.navigate(5) }
            Tip { text: qsTr("Ajustes"); shown: sma.containsMouse; anchors.horizontalCenter: undefined; x: parent.width + 14; y: (parent.height - height) / 2 }
        }
    }
}

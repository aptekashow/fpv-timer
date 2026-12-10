package com.aptekashow.fpvtimer

import android.app.Activity
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.widget.*
import okhttp3.*
import org.json.JSONObject
import java.util.concurrent.TimeUnit

class MainActivity : Activity() {
    private val bg = Color.rgb(8, 13, 24)
    private val panel = Color.rgb(17, 29, 48)
    private val accent = Color.rgb(53, 214, 197)
    private val client = OkHttpClient.Builder().pingInterval(20, TimeUnit.SECONDS).build()
    private var socket: WebSocket? = null
    private lateinit var status: TextView
    private lateinit var host: EditText
    private lateinit var connect: Button
    private lateinit var reset: Button
    private lateinit var cards: LinearLayout
    private lateinit var history: TextView
    private val pilots = linkedMapOf<String, Pilot>()
    private val cardViews = mutableMapOf<String, TextView>()
    private val historyLines = ArrayDeque<String>()

    data class Pilot(
        val id: String,
        var laps: Int = 0,
        var lastMs: Long? = null,
        var bestMs: Long? = null,
        var totalMs: Long = 0,
        var started: Boolean = false,
        var name: String = ""
    )

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.statusBarColor = bg
        window.navigationBarColor = bg
        for (i in 1..6) {
            val id = "FPV-%04d".format(i)
            pilots[id] = Pilot(id = id, name = "Пилот $i")
        }
        buildUi()
        renderPilots()
    }

    private fun buildUi() {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(18, 14, 18, 12)
            setBackgroundColor(bg)
        }
        setContentView(root)

        val title = TextView(this).apply {
            text = "FPV TIMER  •  RACE CONTROL"
            textSize = 25f
            setTextColor(Color.WHITE)
            typeface = Typeface.DEFAULT_BOLD
        }
        root.addView(title)

        val connectionRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 12, 0, 12)
        }
        host = EditText(this).apply {
            setText("192.168.4.1")
            setSingleLine(true)
            textSize = 15f
            setTextColor(Color.WHITE)
            setHintTextColor(Color.LTGRAY)
            setHint("IP приёмника")
            setBackgroundColor(panel)
            setPadding(12, 4, 12, 4)
        }
        connectionRow.addView(host, LinearLayout.LayoutParams(0, 48, 1f))
        connect = Button(this).apply {
            text = "ПОДКЛЮЧИТЬ"
            setOnClickListener { if (socket == null) connectWifi() else disconnectWifi() }
        }
        connectionRow.addView(connect)
        reset = Button(this).apply {
            text = "СБРОС"
            setOnClickListener { resetRace() }
        }
        connectionRow.addView(reset)
        root.addView(connectionRow)

        status = TextView(this).apply {
            text = "ОЖИДАНИЕ ПРИЁМНИКА"
            textSize = 14f
            setTextColor(accent)
            setPadding(0, 2, 0, 12)
        }
        root.addView(status)

        val content = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        cards = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
        }
        content.addView(cards, LinearLayout.LayoutParams(0, 0, 3f).apply { height = LinearLayout.LayoutParams.MATCH_PARENT })
        val historyPanel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(12, 0, 0, 0)
        }
        historyPanel.addView(TextView(this).apply {
            text = "ИСТОРИЯ КРУГОВ"
            textSize = 16f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(Color.WHITE)
        })
        history = TextView(this).apply {
            textSize = 13f
            setTextColor(Color.LTGRAY)
            setPadding(8, 10, 8, 8)
        }
        historyPanel.addView(ScrollView(this).apply { addView(history) },
            LinearLayout.LayoutParams(0, 0, 1f).apply { width = LinearLayout.LayoutParams.MATCH_PARENT })
        content.addView(historyPanel, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 2f))
        root.addView(content, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f))
    }

    private fun connectWifi() {
        val address = host.text.toString().trim().ifBlank { "192.168.4.1" }
        val request = Request.Builder().url("ws://$address:81").build()
        status.text = "ПОДКЛЮЧЕНИЕ К $address..."
        connect.isEnabled = false
        socket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                runOnUiThread {
                    status.text = "ПРИЁМНИК ПОДКЛЮЧЁН  •  $address"
                    connect.text = "ОТКЛЮЧИТЬ"
                    connect.isEnabled = true
                }
                webSocket.send("STATUS")
            }
            override fun onMessage(webSocket: WebSocket, text: String) {
                text.lineSequence().forEach { line ->
                    try { handleEvent(JSONObject(line)) } catch (_: Exception) { }
                }
            }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                runOnUiThread {
                    status.text = "ОШИБКА СВЯЗИ: ${t.message ?: "нет ответа"}"
                    socket = null
                    connect.text = "ПОДКЛЮЧИТЬ"
                    connect.isEnabled = true
                }
            }
            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                runOnUiThread {
                    status.text = "СОЕДИНЕНИЕ ЗАКРЫТО"
                    socket = null
                    connect.text = "ПОДКЛЮЧИТЬ"
                    connect.isEnabled = true
                }
            }
        })
    }

    private fun disconnectWifi() {
        socket?.close(1000, "User disconnect")
        socket = null
        connect.text = "ПОДКЛЮЧИТЬ"
        status.text = "ОТКЛЮЧЕНО"
    }

    private fun resetRace() {
        sendCommand("RESET")
        pilots.values.forEach { p ->
            p.laps = 0
            p.lastMs = null
            p.bestMs = null
            p.totalMs = 0
            p.started = false
        }
        historyLines.clear()
        history.text = ""
        renderPilots()
    }

    private fun sendCommand(command: String) {
        val sent = socket?.send(command) ?: false
        if (!sent) Toast.makeText(this, "Нет соединения с приёмником", Toast.LENGTH_SHORT).show()
    }

    private fun handleEvent(event: JSONObject) {
        val type = event.optString("type")
        val id = event.optString("pilot", event.optString("pilot_id", ""))
        runOnUiThread {
            when (type) {
                "boot" -> status.text = "ПРИЁМНИК ГОТОВ  •  ${event.optString("firmware")}"
                "error" -> status.text = "ОШИБКА: ${event.optString("message")}"
                "status", "telemetry", "start", "lap" -> {
                    val p = pilots[id] ?: return@runOnUiThread
                    if (type == "start") {
                        p.started = true
                        p.laps = 0
                        p.lastMs = null
                        p.totalMs = 0
                    } else if (type == "lap") {
                        val lapMs = event.optLong("lap_time_ms", -1)
                        if (!p.started) {
                            p.started = true
                            p.laps = 0
                            p.totalMs = 0
                        } else if (lapMs >= 0) {
                            p.laps += 1
                            p.lastMs = lapMs
                            p.totalMs = event.optLong("total_time_ms", p.totalMs)
                            if (p.bestMs == null || lapMs < p.bestMs!!) p.bestMs = lapMs
                            addHistory("${p.name}  •  круг ${p.laps}: ${formatMs(lapMs)}")
                        }
                    }
                    renderPilots()
                }
            }
        }
    }

    private fun addHistory(line: String) {
        historyLines.addFirst(line)
        while (historyLines.size > 30) historyLines.removeLast()
        history.text = historyLines.joinToString("\n")
    }

    private fun renderPilots() {
        cards.removeAllViews()
        pilots.values.forEach { p ->
            val text = TextView(this).apply {
                val last = p.lastMs?.let { formatMs(it) } ?: "—"
                val best = p.bestMs?.let { formatMs(it) } ?: "—"
                text = "${p.name}   ${p.id}\nКруги: ${p.laps}     Последний: $last     Лучший: $best"
                textSize = 15f
                setTextColor(Color.WHITE)
                setBackgroundColor(panel)
                setPadding(14, 12, 14, 12)
            }
            val lp = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
            lp.setMargins(0, 0, 0, 8)
            cards.addView(text, lp)
        }
    }

    private fun formatMs(value: Long): String {
        val minutes = value / 60000
        val seconds = (value % 60000) / 1000
        val millis = value % 1000
        return "%02d:%02d.%03d".format(minutes, seconds, millis)
    }

    override fun onDestroy() {
        socket?.close(1000, "Activity destroyed")
        client.dispatcher.executorService.shutdown()
        super.onDestroy()
    }
}

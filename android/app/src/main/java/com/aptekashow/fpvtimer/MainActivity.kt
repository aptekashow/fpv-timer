package com.aptekashow.fpvtimer

import android.app.Activity
import android.app.AlertDialog
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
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
            val savedName = getSharedPreferences("fpv_timer", MODE_PRIVATE).getString("pilot_name_$id", null)
            pilots[id] = Pilot(id = id, name = savedName?.takeIf { it.isNotBlank() } ?: "Пилот $i")
        }
        buildUi()
        renderPilots()
    }

    private fun buildUi() {
        val landscape = resources.configuration.orientation == android.content.res.Configuration.ORIENTATION_LANDSCAPE
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(10, 6, 10, 6)
            setBackgroundColor(bg)
        }
        setContentView(root)

        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        header.addView(TextView(this).apply {
            text = "FPV TIMER"
            textSize = 19f
            setTextColor(Color.WHITE)
            typeface = Typeface.DEFAULT_BOLD
        }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        status = TextView(this).apply {
            text = "ОЖИДАНИЕ ПРИЁМНИКА"
            textSize = 11f
            setTextColor(accent)
            gravity = Gravity.END or Gravity.CENTER_VERTICAL
            maxLines = 1
        }
        header.addView(status)
        root.addView(header)

        val connectionRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 5, 0, 5)
        }
        host = EditText(this).apply {
            setText("192.168.4.1")
            setSingleLine(true)
            textSize = 13f
            setTextColor(Color.WHITE)
            setHintTextColor(Color.LTGRAY)
            setHint("IP")
            setBackgroundColor(panel)
            setPadding(9, 0, 9, 0)
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_URI
        }
        connectionRow.addView(host, LinearLayout.LayoutParams(0, 42, 1f).apply { setMargins(0, 0, 6, 0) })
        connect = Button(this).apply {
            text = "Wi-Fi"
            textSize = 11f
            minWidth = 0
            setPadding(8, 0, 8, 0)
            isAllCaps = false
            setOnClickListener { if (socket == null) connectWifi() else disconnectWifi() }
        }
        connectionRow.addView(connect, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, 42).apply { setMargins(0, 0, 6, 0) })
        reset = Button(this).apply {
            text = "СБРОС"
            textSize = 11f
            minWidth = 0
            setPadding(7, 0, 7, 0)
            isAllCaps = false
            setOnClickListener { resetRace() }
        }
        connectionRow.addView(reset, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, 42))
        root.addView(connectionRow)

        root.addView(TextView(this).apply {
            text = "ПИЛОТЫ"
            textSize = 11f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(accent)
            setPadding(0, 2, 0, 4)
        })
        cards = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        root.addView(cards, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, if (landscape) 5f else 6f))
        root.addView(TextView(this).apply {
            text = "ИСТОРИЯ КРУГОВ"
            textSize = 11f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(accent)
            setPadding(0, 4, 0, 3)
        })
        history = TextView(this).apply {
            textSize = 11f
            setTextColor(Color.LTGRAY)
            setPadding(7, 5, 7, 5)
            setBackgroundColor(panel)
        }
        val historyScroll = ScrollView(this).apply { addView(history) }
        root.addView(historyScroll, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 2f))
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
        val columns = if (resources.configuration.orientation == android.content.res.Configuration.ORIENTATION_LANDSCAPE) 3 else 2
        pilots.values.toList().chunked(columns).forEach { rowPilots ->
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            rowPilots.forEachIndexed { index, p ->
                val last = p.lastMs?.let { formatMs(it) } ?: "--:--.---"
                val best = p.bestMs?.let { formatMs(it) } ?: "--:--.---"
                val card = TextView(this).apply {
                    text = "${p.name}  •  ${p.id}\nКРУГИ  ${p.laps}\nПосл. $last\nЛуч.  $best"
                    textSize = 11f
                    setTextColor(Color.WHITE)
                    setBackgroundColor(panel)
                    setPadding(8, 4, 5, 4)
                    gravity = Gravity.CENTER_VERTICAL
                    maxLines = 4
                    isClickable = true
                    isFocusable = true
                    setOnClickListener { showRenameDialog(p) }
                }
                val lp = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f)
                lp.setMargins(if (index == 0) 0 else 4, 0, if (index == rowPilots.lastIndex) 0 else 4, 6)
                row.addView(card, lp)
                cardViews[p.id] = card
            }
            cards.addView(row, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        }
    }

    private fun showRenameDialog(pilot: Pilot) {
        val input = EditText(this).apply {
            setSingleLine(true)
            setText(pilot.name)
            setSelection(text.length)
            hint = "Имя пилота"
            setPadding(24, 12, 24, 12)
        }
        AlertDialog.Builder(this)
            .setTitle("Переименовать " + pilot.id)
            .setView(input)
            .setNegativeButton("Отмена", null)
            .setPositiveButton("Сохранить") { _, _ ->
                val newName = input.text.toString().trim()
                if (newName.isNotEmpty()) {
                    pilot.name = newName.take(24)
                    getSharedPreferences("fpv_timer", MODE_PRIVATE)
                        .edit().putString("pilot_name_" + pilot.id, pilot.name).apply()
                    renderPilots()
                } else {
                    Toast.makeText(this, "Введите имя пилота", Toast.LENGTH_SHORT).show()
                }
            }
            .show()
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

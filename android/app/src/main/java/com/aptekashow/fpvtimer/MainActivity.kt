package com.aptekashow.fpvtimer

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Typeface
import android.media.AudioManager
import android.media.MediaPlayer
import android.media.ToneGenerator
import android.net.Uri
import android.os.Bundle
import android.content.res.Configuration
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.Gravity
import android.view.View
import android.widget.*
import androidx.documentfile.provider.DocumentFile
import okhttp3.*
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import kotlin.math.max

class MainActivity : Activity() {
    data class Palette(val bg:Int,val panel:Int,val text:Int,val muted:Int,val accent:Int,val button:Int,val border:Int)
    private val themes = linkedMapOf(
        "Светлая (Ozon)" to Palette(Color.rgb(243,247,252),Color.WHITE,Color.rgb(23,43,77),Color.rgb(100,116,139),Color.rgb(0,91,255),Color.rgb(0,91,255),Color.rgb(215,227,243)),
        "Темная (Pornhub)" to Palette(Color.rgb(8,8,8),Color.rgb(23,23,23),Color.WHITE,Color.rgb(163,163,163),Color.rgb(255,153,0),Color.rgb(255,153,0),Color.rgb(51,51,51)),
        "Цветная (Google)" to Palette(Color.rgb(248,249,250),Color.WHITE,Color.rgb(32,33,36),Color.rgb(95,99,104),Color.rgb(66,133,244),Color.rgb(52,168,83),Color.rgb(218,220,224))
    )
    private val prefs by lazy { getSharedPreferences("fpv_timer", MODE_PRIVATE) }
    private var themeName = "Темная (Pornhub)"
    private val c get() = themes[themeName] ?: themes.values.first()
    private val client = OkHttpClient.Builder().pingInterval(20,TimeUnit.SECONDS).build()
    private var socket:WebSocket? = null
    private val handler = Handler(Looper.getMainLooper())
    private var phase = "idle"
    private var countdownAt = 0L
    private var raceAt = 0L
    private var lastBeep = -1
    private var raceLaps = 5
    private var musicEnabled = true
    private var musicFolder:Uri? = null
    private var musicTrack:Uri? = null
    private var player:MediaPlayer? = null
    private var tones:ToneGenerator? = null
    private lateinit var status:TextView
    private lateinit var host:EditText
    private lateinit var connect:Button
    private lateinit var cards:LinearLayout
    private lateinit var history:TextView
    private lateinit var raceLabel:TextView
    private lateinit var countdownLabel:TextView
    private lateinit var startButton:Button
    private lateinit var stopButton:Button
    private val pilots = linkedMapOf<String,Pilot>()
    private val records = mutableListOf<LapRecord>()

    data class Pilot(val id:String,var name:String,var laps:Int=0,var last:Long?=null,var best:Long?=null,
        var total:Long=0,var started:Boolean=false,var finished:Boolean=false,var status:String="ОЖИДАНИЕ",
        var lastCrossing:Long?=null,val lapTimes:MutableList<Long> = mutableListOf())
    data class LapRecord(val pilotId:String,val lap:Int,val lapMs:Long,val totalMs:Long)

    private val countdown = object:Runnable {
        override fun run() {
            if(phase!="countdown") return
            val elapsed=(SystemClock.elapsedRealtime()-countdownAt)/1000.0
            val second=elapsed.toInt()
            countdownLabel.text=if(elapsed<10) (10-second).toString() else "СТАРТ!"
            if(second in 7..9 && second!=lastBeep) { lastBeep=second; beep(false) }
            if(elapsed>=10) {
                phase="running"; raceAt=SystemClock.elapsedRealtime()
                raceLabel.text="ЗАЕЗД ИДЁТ"; countdownLabel.text="СТАРТ!"
                beep(true); handler.postDelayed({ playMusic() },1050)
                updateControls(); renderPilots(); return
            }
            handler.postDelayed(this,50)
        }
    }

    override fun onCreate(savedInstanceState:Bundle?) {
        super.onCreate(savedInstanceState)
        themeName=prefs.getString("theme","Темная (Pornhub)") ?: "Темная (Pornhub)"
        raceLaps=prefs.getInt("race_laps",5).coerceIn(1,50)
        musicEnabled=prefs.getBoolean("music_enabled",true)
        musicFolder=prefs.getString("music_folder",null)?.let(Uri::parse)
        musicTrack=prefs.getString("music_track",null)?.let(Uri::parse)
        tones=ToneGenerator(AudioManager.STREAM_MUSIC,90)
        for(i in 1..6) {
            val id="FPV-%04d".format(i)
            pilots[id]=Pilot(id,prefs.getString("pilot_name_"+id,"Пилот "+i) ?: "Пилот "+i)
        }
        buildUi()
    }

    override fun onConfigurationChanged(newConfig:Configuration) {
        super.onConfigurationChanged(newConfig)
        buildUi()
    }

    private fun dp(n:Int)= (n*resources.displayMetrics.density+0.5f).toInt()
    private fun text(s:String,size:Float=13f,color:Int=c.text,bold:Boolean=false)=TextView(this).apply {
        text=s;textSize=size;setTextColor(color);if(bold) typeface=Typeface.DEFAULT_BOLD
    }
    private fun btn(s:String,action:()->Unit)=Button(this).apply {
        text=s;isAllCaps=false;textSize=11f;setTextColor(Color.WHITE);setBackgroundColor(c.button)
        setPadding(dp(7),0,dp(7),0);setOnClickListener{action()}
    }

    private fun buildUi() {
        window.statusBarColor=c.bg;window.navigationBarColor=c.bg
        val scroll=ScrollView(this).apply{setBackgroundColor(c.bg)}
        val root=LinearLayout(this).apply{orientation=LinearLayout.VERTICAL;setPadding(dp(10),dp(8),dp(10),dp(12));setBackgroundColor(c.bg)}
        scroll.addView(root);setContentView(scroll)
        val head=LinearLayout(this).apply{gravity=Gravity.CENTER_VERTICAL}
        head.addView(text("FPV TIMER",21f,c.accent,true),LinearLayout.LayoutParams(0,-2,1f))
        status=text("ОЖИДАНИЕ ПРИЁМНИКА",10f,c.muted,true);head.addView(status)
        root.addView(head)
        val conn=LinearLayout(this).apply{gravity=Gravity.CENTER_VERTICAL;setPadding(0,dp(7),0,dp(6))}
        host=EditText(this).apply{
            setText(prefs.getString("receiver_ip","192.168.4.1"));setSingleLine(true);textSize=13f
            setTextColor(c.text);setHintTextColor(c.muted);setBackgroundColor(c.panel);setPadding(dp(8),0,dp(8),0)
            inputType=android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_URI
        }
        conn.addView(host,LinearLayout.LayoutParams(0,dp(44),1f).apply{marginEnd=dp(5)})
        connect=btn(if(socket==null)"ПОДКЛЮЧИТЬ" else "ОТКЛЮЧИТЬ"){if(socket==null)connectWifi() else disconnectWifi()}
        conn.addView(connect)
        conn.addView(btn("НАСТРОЙКИ"){showSettings()},LinearLayout.LayoutParams(-2,dp(44)).apply{marginStart=dp(5)})
        root.addView(conn)
        val controls=LinearLayout(this).apply{gravity=Gravity.CENTER_VERTICAL}
        raceLabel=text("ГОТОВ К ЗАЕЗДУ",12f,c.accent,true)
        controls.addView(raceLabel,LinearLayout.LayoutParams(0,-2,1f))
        countdownLabel=text("10",21f,c.accent,true);controls.addView(countdownLabel)
        startButton=btn("▶ СТАРТ"){startRace()}
        controls.addView(startButton,LinearLayout.LayoutParams(-2,dp(44)).apply{marginStart=dp(7)})
        stopButton=btn("■ СТОП"){stopRace()}
        controls.addView(stopButton,LinearLayout.LayoutParams(-2,dp(44)).apply{marginStart=dp(5)})
        root.addView(controls)
        root.addView(text("ПИЛОТЫ • НАЖМИТЕ НА КАРТОЧКУ ДЛЯ ПЕРЕИМЕНОВАНИЯ",10f,c.muted,true).apply{setPadding(0,dp(7),0,dp(3))})
        cards=LinearLayout(this).apply{orientation=LinearLayout.VERTICAL};root.addView(cards)
        root.addView(text("ИСТОРИЯ КРУГОВ",11f,c.muted,true).apply{setPadding(0,dp(9),0,dp(4))})
        history=text("Пока нет кругов",11f,c.text).apply{setPadding(dp(8),dp(7),dp(8),dp(7));setBackgroundColor(c.panel)}
        root.addView(history)
        val footer=LinearLayout(this).apply{gravity=Gravity.END;setPadding(0,dp(7),0,0)}
        footer.addView(btn("РЕЗУЛЬТАТЫ"){showResults()})
        footer.addView(btn("СБРОС"){resetRace()},LinearLayout.LayoutParams(-2,dp(44)).apply{marginStart=dp(6)})
        root.addView(footer)
        renderPilots();updateControls()
        if(socket!=null){status.text="ПРИЁМНИК ПОДКЛЮЧЁН";connect.text="ОТКЛЮЧИТЬ"}
        if(phase=="running"){raceLabel.text="ЗАЕЗД ИДЁТ";countdownLabel.text="СТАРТ!"}
        if(phase=="stopped"){countdownLabel.text="ФИНИШ"}
    }

    private fun connectWifi() {
        val ip=host.text.toString().trim().ifBlank{"192.168.4.1"}
        prefs.edit().putString("receiver_ip",ip).apply()
        status.text="ПОДКЛЮЧЕНИЕ К "+ip+"...";connect.isEnabled=false
        socket=client.newWebSocket(Request.Builder().url("ws://"+ip+":81").build(),object:WebSocketListener(){
            override fun onOpen(webSocket:WebSocket,response:Response){
                runOnUiThread{status.text="ПРИЁМНИК ПОДКЛЮЧЁН • "+ip;connect.text="ОТКЛЮЧИТЬ";connect.isEnabled=true}
                webSocket.send("STATUS")
            }
            override fun onMessage(webSocket:WebSocket,text:String){
                text.lineSequence().filter{it.isNotBlank()}.forEach{try{handleEvent(JSONObject(it))}catch(_:Exception){}}
            }
            override fun onFailure(webSocket:WebSocket,t:Throwable,response:Response?){
                runOnUiThread{status.text="ОШИБКА СВЯЗИ: "+(t.message?:"нет ответа");socket=null;connect.text="ПОДКЛЮЧИТЬ";connect.isEnabled=true}
            }
            override fun onClosed(webSocket:WebSocket,code:Int,reason:String){
                runOnUiThread{status.text="СОЕДИНЕНИЕ ЗАКРЫТО";socket=null;connect.text="ПОДКЛЮЧИТЬ";connect.isEnabled=true}
            }
        })
    }
    private fun disconnectWifi(){socket?.close(1000,"User disconnect");socket=null;connect.text="ПОДКЛЮЧИТЬ";status.text="ОТКЛЮЧЕНО"}
    private fun sendCommand(s:String){if(socket?.send(s)!=true)Toast.makeText(this,"Нет соединения с приёмником",Toast.LENGTH_SHORT).show()}

    private fun handleEvent(e:JSONObject) {
        val kind=e.optString("type");val id=e.optString("pilot",e.optString("pilot_id",""))
        runOnUiThread {
            when(kind){
                "boot"->status.text="ПРИЁМНИК ГОТОВ • "+e.optString("firmware")
                "error"->status.text="ОШИБКА: "+e.optString("message")
                "status","telemetry"->pilots[id]?.let{p->
                    if(kind=="status"&&!p.finished)p.status=e.optString("state","НА СВЯЗИ").uppercase()
                    if(kind=="telemetry"&&!p.finished&&!p.started)p.status="СИГНАЛ BLE"
                    renderPilots()
                }
                "start","lap"->{
                    val p=pilots[id]?:return@runOnUiThread
                    if(phase!="running"||p.finished)return@runOnUiThread
                    val now=SystemClock.elapsedRealtime()
                    val lap=if(!p.started)max(0L,now-raceAt) else {
                        val fw=e.optLong("lap_time_ms",-1);if(fw>=0)fw else max(0L,now-(p.lastCrossing?:now))
                    }
                    p.started=true;p.laps++;p.last=lap;p.lastCrossing=now;p.total+=lap;p.lapTimes.add(lap)
                    if(p.best==null||lap<p.best!!)p.best=lap
                    p.finished=p.laps>=raceLaps;p.status=if(p.finished)"ФИНИШ" else "В ЗАЕЗДЕ"
                    records.add(LapRecord(id,p.laps,lap,p.total))
                    val old=history.text.toString().takeUnless{it=="Пока нет кругов"}?: ""
                    val eventLine=p.name+" • круг "+p.laps+": "+formatMs(lap)+(if(p.finished)" • ФИНИШ" else "")
                    history.text=(eventLine+(if(old.isBlank())"" else "\n"+old)).lineSequence().take(35).joinToString("\n")
                    if(pilots.values.all{it.finished})stopRace(true)
                    renderPilots()
                }
            }
        }
    }

    private fun renderPilots() {
        cards.removeAllViews()
        val cols=if(resources.configuration.orientation==android.content.res.Configuration.ORIENTATION_LANDSCAPE)3 else 2
        pilots.values.toList().chunked(cols).forEach{group->
            val row=LinearLayout(this).apply{orientation=LinearLayout.HORIZONTAL}
            group.forEachIndexed{index,p->
                val total=if(p.started&&!p.finished&&phase=="running")formatMs(SystemClock.elapsedRealtime()-raceAt) else formatMs(p.total)
                val card=text(p.name+" • "+p.id+"\n"+p.status+"   КРУГИ "+p.laps+"/"+raceLaps+
                    "\nПосл. "+(p.last?.let{formatMs(it)}?:"—")+"\nЛуч. "+(p.best?.let{formatMs(it)}?:"—")+"\nОбщее "+total,
                    if(cols==3)10.5f else 12f,if(p.status=="ЧМО")Color.RED else c.text)
                card.setBackgroundColor(c.panel);card.setPadding(dp(8),dp(7),dp(5),dp(7));card.gravity=Gravity.CENTER_VERTICAL
                card.isClickable=true;card.setOnClickListener{renamePilot(p)}
                row.addView(card,LinearLayout.LayoutParams(0,dp(if(cols==3)112 else 126),1f).apply{
                    setMargins(if(index==0)0 else dp(3),dp(2),if(index==group.lastIndex)0 else dp(3),dp(4))
                })
            }
            if(group.size<cols)repeat(cols-group.size){row.addView(View(this),LinearLayout.LayoutParams(0,dp(112),1f))}
            cards.addView(row)
        }
    }
    private fun renamePilot(p:Pilot){
        val input=EditText(this).apply{setSingleLine(true);setText(p.name);setSelection(text.length)}
        AlertDialog.Builder(this).setTitle("Переименовать "+p.id).setView(input).setNegativeButton("Отмена",null)
            .setPositiveButton("Сохранить"){_,_->val v=input.text.toString().trim();if(v.isNotEmpty()){
                p.name=v.take(24);prefs.edit().putString("pilot_name_"+p.id,p.name).apply();renderPilots()
            }}.show()
    }

    private fun startRace(){
        if(socket==null){Toast.makeText(this,"Сначала подключитесь к приёмнику",Toast.LENGTH_SHORT).show();return}
        if(phase=="countdown"||phase=="running")return
        if(phase=="stopped"){Toast.makeText(this,"Сначала сбросьте результаты",Toast.LENGTH_SHORT).show();return}
        phase="countdown";countdownAt=SystemClock.elapsedRealtime();lastBeep=-1
        raceLabel.text="ПОДГОТОВКА К СТАРТУ";handler.removeCallbacks(countdown);handler.post(countdown);updateControls()
    }
    private fun beep(long:Boolean){
        try{tones?.startTone(if(long)ToneGenerator.TONE_PROP_ACK else ToneGenerator.TONE_PROP_BEEP,if(long)1000 else 160)}catch(_:Exception){}
    }
    private fun playMusic(){
        if(phase!="running"||!musicEnabled)return
        val uri=musicTrack?:musicFiles().firstOrNull()?.uri?:return
        try{
            stopMusic()
            player=MediaPlayer().apply{
                setDataSource(this@MainActivity,uri);isLooping=false
                setOnPreparedListener{if(phase=="running")it.start()}
                setOnErrorListener{mp,_,_->mp.release();player=null;true}
                prepareAsync()
            }
        }catch(_:Exception){Toast.makeText(this,"Не удалось запустить MP3",Toast.LENGTH_SHORT).show()}
    }
    private fun stopMusic(){try{player?.stop()}catch(_:Exception){};player?.release();player=null}
    private fun stopRace(all:Boolean=false){
        if(phase!="countdown"&&phase!="running")return
        handler.removeCallbacks(countdown);stopMusic()
        val elapsed=if(phase=="running")max(0L,SystemClock.elapsedRealtime()-raceAt) else 0L
        phase="stopped"
        pilots.values.filter{!it.finished}.forEach{it.status="ЧМО";if(it.started)it.total=elapsed}
        raceLabel.text=if(all)"ВСЕ ФИНИШИРОВАЛИ" else "ЗАЕЗД ОСТАНОВЛЕН"
        countdownLabel.text="ФИНИШ";updateControls();renderPilots()
    }
    private fun updateControls(){
        startButton.isEnabled=phase=="idle"||phase=="stopped"
        stopButton.isEnabled=phase=="countdown"||phase=="running"
    }
    private fun resetRace(){
        if(socket==null){Toast.makeText(this,"Сначала подключитесь к приёмнику",Toast.LENGTH_SHORT).show();return}
        AlertDialog.Builder(this).setTitle("Сброс заезда").setMessage("Очистить результаты всех пилотов?")
            .setNegativeButton("Отмена",null).setPositiveButton("СБРОС"){_,_->
                handler.removeCallbacks(countdown);stopMusic();sendCommand("RESET")
                pilots.values.forEach{p->p.laps=0;p.last=null;p.best=null;p.total=0;p.started=false;p.finished=false
                    p.status="ОЖИДАНИЕ";p.lastCrossing=null;p.lapTimes.clear()}
                records.clear();history.text="Пока нет кругов";phase="idle";raceLabel.text="ГОТОВ К ЗАЕЗДУ"
                countdownLabel.text="10";updateControls();renderPilots()
            }.show()
    }

    private fun showResults(){
        val colors=c;val dialog=AlertDialog.Builder(this).create()
        val root=LinearLayout(this).apply{orientation=LinearLayout.VERTICAL;setPadding(dp(12),dp(10),dp(12),dp(8));setBackgroundColor(colors.bg)}
        root.addView(text("ИТОГОВЫЕ РЕЗУЛЬТАТЫ",18f,colors.text,true))
        root.addView(text("Нажмите на пилота, чтобы увидеть график кругов",10f,colors.muted).apply{setPadding(0,dp(5),0,dp(8))})
        val header=LinearLayout(this).apply{setBackgroundColor(colors.border);setPadding(dp(3),dp(7),dp(3),dp(7))}
        listOf("МЕСТО","ПИЛОТ","КРУГИ","ОБЩЕЕ","ЛУЧШИЙ","СТАТУС").forEach{header.addView(text(it,8.5f,colors.text,true),LinearLayout.LayoutParams(0,-2,if(it=="ПИЛОТ")1.5f else 1f))}
        root.addView(header)
        val list=LinearLayout(this).apply{orientation=LinearLayout.VERTICAL}
        val ordered=pilots.values.sortedWith(compareBy<Pilot>({if(it.finished)0 else 1},{if(it.finished)it.total else Long.MAX_VALUE},{-it.laps},{it.name.lowercase()}))
        ordered.forEachIndexed{index,pilot->
            val row=LinearLayout(this).apply{gravity=Gravity.CENTER_VERTICAL;setPadding(dp(3),dp(9),dp(3),dp(9))
                setBackgroundColor(if(index%2==0)colors.panel else colors.bg);isClickable=true;setOnClickListener{showChart(pilot)}}
            val total=if(pilot.started&&!pilot.finished&&phase=="running")formatMs(SystemClock.elapsedRealtime()-raceAt) else formatMs(pilot.total)
            listOf((index+1).toString(),pilot.name,pilot.laps.toString(),total,pilot.best?.let{formatMs(it)}?:"—",pilot.status)
                .forEachIndexed{col,value->row.addView(text(value,9f,if(col==5&&pilot.status=="ЧМО")Color.RED else colors.text,col==0),
                    LinearLayout.LayoutParams(0,-2,if(col==1)1.5f else 1f))}
            list.addView(row)
        }
        val scroll=ScrollView(this);scroll.addView(list);root.addView(scroll,LinearLayout.LayoutParams(-1,0,1f))
        root.addView(btn("ЗАКРЫТЬ"){dialog.dismiss()},LinearLayout.LayoutParams(-1,dp(44)).apply{topMargin=dp(7)})
        dialog.setView(root);dialog.show()
        dialog.window?.setLayout((resources.displayMetrics.widthPixels*.97f).toInt(),(resources.displayMetrics.heightPixels*.88f).toInt())
    }

    private fun showChart(p:Pilot){
        val colors=c;val dialog=AlertDialog.Builder(this).create()
        val root=LinearLayout(this).apply{orientation=LinearLayout.VERTICAL;setPadding(dp(12),dp(10),dp(12),dp(8));setBackgroundColor(colors.bg)}
        root.addView(text(p.name+" • ГРАФИК КРУГОВ",18f,colors.text,true))
        root.addView(text("Лучший круг: "+(p.best?.let{formatMs(it)}?:"—")+"    Кругов: "+p.lapTimes.size,11f,colors.muted))
        root.addView(ChartView(p.lapTimes.toList(),colors),LinearLayout.LayoutParams(-1,0,1f))
        root.addView(btn("НАЗАД"){dialog.dismiss()},LinearLayout.LayoutParams(-1,dp(44)).apply{topMargin=dp(7)})
        dialog.setView(root);dialog.show();dialog.window?.setLayout((resources.displayMetrics.widthPixels*.97f).toInt(),(resources.displayMetrics.heightPixels*.8f).toInt())
    }
    private inner class ChartView(private val values:List<Long>,private val colors:Palette):View(this@MainActivity){
        private val paint=Paint(Paint.ANTI_ALIAS_FLAG)
        override fun onDraw(canvas:Canvas){
            canvas.drawColor(colors.panel)
            if(values.isEmpty()){paint.color=colors.muted;paint.textSize=dp(14).toFloat();canvas.drawText("Пилот ещё не проехал ни одного круга",dp(12).toFloat(),height/2f,paint);return}
            val l=dp(62).toFloat();val r=width-dp(16).toFloat();val t=dp(24).toFloat();val b=height-dp(42).toFloat()
            val lo=values.minOrNull()!!.toFloat();val hi=values.maxOrNull()!!.toFloat();val span=max(1f,hi-lo)
            paint.color=colors.muted;paint.strokeWidth=dp(1).toFloat();canvas.drawLine(l,t,l,b,paint);canvas.drawLine(l,b,r,b,paint)
            paint.textSize=dp(9).toFloat();canvas.drawText(formatMs(hi.toLong()),dp(2).toFloat(),t+dp(4),paint);canvas.drawText(formatMs(lo.toLong()),dp(2).toFloat(),b,paint)
            val pts=values.mapIndexed{i,v->(l+(r-l)*i.toFloat()/max(1,values.lastIndex)) to (b-(v-lo)/span*(b-t))}
            paint.color=colors.accent;paint.strokeWidth=dp(3).toFloat();paint.style=Paint.Style.STROKE
            for(i in 0 until pts.lastIndex)canvas.drawLine(pts[i].first,pts[i].second,pts[i+1].first,pts[i+1].second,paint)
            paint.style=Paint.Style.FILL
            pts.forEachIndexed{i,pt->canvas.drawCircle(pt.first,pt.second,dp(4).toFloat(),paint);paint.color=colors.text;paint.textSize=dp(8).toFloat()
                canvas.drawText(formatMs(values[i]),pt.first-dp(16),pt.second-dp(10),paint);canvas.drawText((i+1).toString(),pt.first-dp(3),b+dp(19),paint);paint.color=colors.accent}
        }
    }

    private fun showSettings(){
        val colors=c
        val box=LinearLayout(this).apply{orientation=LinearLayout.VERTICAL;setPadding(dp(18),dp(4),dp(18),dp(4))}
        box.addView(text("КРУГОВ ДО ФИНИША",12f,colors.text,true))
        val laps=EditText(this).apply{inputType=android.text.InputType.TYPE_CLASS_NUMBER;setText(raceLaps.toString());setTextColor(colors.text)}
        box.addView(laps)
        val music=CheckBox(this).apply{text="Музыка после стартового сигнала";isChecked=musicEnabled;setTextColor(colors.text)}
        box.addView(music)
        box.addView(text("ТЕМА ОФОРМЛЕНИЯ",12f,colors.text,true).apply{setPadding(0,dp(8),0,dp(3))})
        box.addView(btn(themeName){chooseTheme()},LinearLayout.LayoutParams(-1,dp(44)))
        box.addView(text("ПАПКА С МУЗЫКОЙ",12f,colors.text,true).apply{setPadding(0,dp(8),0,dp(3))})
        box.addView(text(musicFolder?.lastPathSegment?:"Не выбрана",10f,colors.muted))
        box.addView(btn("ВЫБРАТЬ ПАПКУ"){startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT_TREE),701)},LinearLayout.LayoutParams(-1,dp(44)))
        box.addView(btn("ВЫБРАТЬ MP3"){chooseMusic()},LinearLayout.LayoutParams(-1,dp(44)).apply{topMargin=dp(4)})
        AlertDialog.Builder(this).setTitle("Настройки").setView(box).setNegativeButton("Отмена",null)
            .setPositiveButton("СОХРАНИТЬ"){_,_->raceLaps=laps.text.toString().toIntOrNull()?.coerceIn(1,50)?:5
                musicEnabled=music.isChecked;prefs.edit().putInt("race_laps",raceLaps).putBoolean("music_enabled",musicEnabled).apply();renderPilots()}
            .show()
    }
    private fun chooseTheme(){
        val names=themes.keys.toTypedArray()
        AlertDialog.Builder(this).setTitle("Цветовая схема").setSingleChoiceItems(names,names.indexOf(themeName)){d,which->
            themeName=names[which];prefs.edit().putString("theme",themeName).apply();d.dismiss();buildUi()
        }.setNegativeButton("Отмена",null).show()
    }
    private fun chooseMusic(){
        val files=musicFiles()
        if(files.isEmpty()){Toast.makeText(this,"Выберите папку, в которой лежат MP3",Toast.LENGTH_SHORT).show();return}
        val names=files.map{it.name?:"audio.mp3"}.toTypedArray()
        AlertDialog.Builder(this).setTitle("Музыка после старта").setItems(names){_,i->
            musicTrack=files[i].uri;prefs.edit().putString("music_track",musicTrack.toString()).apply()
        }.show()
    }
    private fun musicFiles():List<DocumentFile>{
        val uri=musicFolder?:return emptyList()
        return try{DocumentFile.fromTreeUri(this,uri)?.listFiles()?.filter{it.isFile&&(it.name?.lowercase()?.endsWith(".mp3")==true||it.type=="audio/mpeg")}?.sortedBy{it.name?.lowercase()}?:emptyList()}catch(_:Exception){emptyList()}
    }
    @Deprecated("Deprecated in Android API")
    override fun onActivityResult(requestCode:Int,resultCode:Int,data:Intent?){
        super.onActivityResult(requestCode,resultCode,data)
        if(requestCode==701&&resultCode==RESULT_OK){
            val uri=data?.data?:return;val flags=data.flags and (Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
            contentResolver.takePersistableUriPermission(uri,flags);musicFolder=uri;musicTrack=null
            prefs.edit().putString("music_folder",uri.toString()).remove("music_track").apply()
            Toast.makeText(this,"Папка с музыкой выбрана",Toast.LENGTH_SHORT).show()
        }
    }
    private fun formatMs(v:Long):String{val n=max(0L,v);return "%02d:%02d.%03d".format(n/60000,(n%60000)/1000,n%1000)}

    override fun onDestroy(){
        handler.removeCallbacksAndMessages(null);stopMusic();socket?.close(1000,"Activity destroyed")
        tones?.release();tones=null;client.dispatcher.executorService.shutdown();super.onDestroy()
    }
}

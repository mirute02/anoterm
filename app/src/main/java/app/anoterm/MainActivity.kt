package app.anoterm

import android.Manifest
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.Lifecycle
import android.os.SystemClock
import android.view.WindowManager
import app.anoterm.theme.AnotermTheme
import app.anoterm.ui.lock.AppLock
import kotlinx.coroutines.launch

// enableEdgeToEdge() が API 28 以下でナビゲーションバーに敷く背景色。ライブラリの既定の
// ダーク用と同じ値。29 以上では使われず、3 ボタンのときの下地はシステムが描く。
private val NavigationBarScrim = Color.argb(0x80, 0x1b, 0x1b, 0x1b)

class MainActivity : AppCompatActivity() {

  // Android 13+ で FG Service の常駐通知を出すには POST_NOTIFICATIONS の runtime 許可が必要。
  // 落ちても FG Service 自体は動くが通知が無音・不可視になるので UX 的には取得を試みる。
  private val notificationPermissionLauncher =
      registerForActivityResult(ActivityResultContracts.RequestPermission()) { /* 結果は問わない */ }

  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)
    // 配色は端末の設定によらず常にダーク（AnotermTheme）。引数なしの enableEdgeToEdge() は
    // システムバーの描き方を端末のライト / ダークから決めるので、端末がライトだと
    // ステータスバーは暗いアイコンが暗い背景に載って時計も電池も読めず、3 ボタンの
    // ナビゲーションバーは白い帯になる。スタイルは既定のまま、「ダークか」の判定にだけ
    // 常に true を返して、端末がダークのときと同じ描き方に固定する。
    enableEdgeToEdge(
        statusBarStyle = SystemBarStyle.auto(Color.TRANSPARENT, Color.TRANSPARENT) { true },
        navigationBarStyle = SystemBarStyle.auto(NavigationBarScrim, NavigationBarScrim) { true },
    )
    maybeRequestNotificationPermission()
    observeSecureScreen()
    setContent {
      AnotermTheme {
        // ルート Surface にフォーカスのない領域タップで IME を閉じる動作を仕込む。
        // Compose 標準の TextField フォーカスを外すと自動で IME が閉じる。
        // clickable(indication = null) にしているのでリップルや視覚変化は出ない。
        // 子要素の clickable / Button などは優先的に取られるので影響しない。
        // ターミナル画面は Android View 経由で独自 focus を持つため、ここでの clearFocus()
        // では IME が閉じない（必要なら view 側で個別制御）。
        val focusManager = LocalFocusManager.current
        val keyboard = LocalSoftwareKeyboardController.current
        Surface(
            modifier =
                Modifier.fillMaxSize().clickable(
                    interactionSource = remember { MutableInteractionSource() },
                    indication = null,
                ) {
                  focusManager.clearFocus()
                  keyboard?.hide()
                },
            color = MaterialTheme.colorScheme.background,
        ) {
          MainNavigation()
        }
      }
    }
  }

  override fun onStart() {
    super.onStart()
    // 背面にいた時間が猶予を超えていればロックを掛け直す。SessionManager への通知より
    // 先に判定しておく（再接続そのものは止めない。ロック画面の裏で繋がっていてよい）。
    val prefs = AnotermApp.get().prefs
    AppLock.onForegrounded(
        enabled = prefs.biometricLockEnabled.value,
        now = SystemClock.elapsedRealtime(),
        graceSeconds = prefs.lockGraceSeconds.value,
    )
    // 前面になったことを SessionManager に通知。切断中の host タブがあればここで自動再接続が動く。
    AnotermApp.get().sessionManager.setAppForeground(true)
    // 接続中にバックグラウンドへ移ってから接続が完了した等の理由で FGS の起動が
    // 拒否（ForegroundServiceStartNotAllowedException）されていた場合の再試行。
    // ここは確実に前面なので startForegroundService は成功する。生存セッションが
    // あるときだけ起動し、通知本文（セッション数）も最新化される。
    if (AnotermApp.get().sessionManager.activeTabIds().isNotEmpty()) {
      app.anoterm.ssh.SshForegroundService.start(this)
    }
  }

  override fun onStop() {
    AppLock.onBackgrounded(SystemClock.elapsedRealtime())
    // 背面では自動再接続を止める（Doze 下の連続失敗による電池浪費を避ける）。
    AnotermApp.get().sessionManager.setAppForeground(false)
    super.onStop()
  }

  /**
   * FLAG_SECURE を設定に追従させる。
   *
   * これが無いと「最近使ったアプリ」のサムネイルに端末の中身がそのまま残り、
   * 生体認証を通さずに読めてしまう。スクリーンショットも同時に禁じられる。
   */
  private fun observeSecureScreen() {
    lifecycleScope.launch {
      repeatOnLifecycle(Lifecycle.State.CREATED) {
        AnotermApp.get().prefs.secureScreen.collect { secure ->
          if (secure) {
            window.setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE)
          } else {
            window.clearFlags(WindowManager.LayoutParams.FLAG_SECURE)
          }
        }
      }
    }
  }

  private fun maybeRequestNotificationPermission() {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
    val granted =
        ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
    if (granted) return
    notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
  }
}

"""One-time split of historical bot noise from real-user security events."""
import sqlite3
import sys

db = sys.argv[1]
con = sqlite3.connect(db)
with con:
    rejected = con.execute("""
        update events set kind='bot'
        where kind='security' and what in (
          'Регистрация бота отклонена',
          'Регистрация отклонена: имя из случайных букв'
        )
    """).rowcount
    unknown = con.execute("""
        update events set kind='bot', what='Неудачный вход: неизвестная почта'
        where kind='security' and what='Неудачный вход: неверная почта или пароль'
          and not exists (select 1 from users where users.email=events.email)
    """).rowcount
print(f'moved rejected={rejected} unknown_login={unknown}')
print('events', con.execute('select kind,count(*) from events group by kind order by kind').fetchall())
print('lock_columns', [row[1] for row in con.execute('pragma table_info(users)')
                       if row[1] in ('failed_logins', 'lock_until')])

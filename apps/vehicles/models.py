from decimal import Decimal
from django.db import models
from django.contrib.auth.models import User


class VehicleTransaction(models.Model):
    """
    Одна операция со складом авто.
    Машина выступает расчётным средством: принята от одного объекта,
    передана подрядчику в зачёт услуг на другом объекте.
    """
    organization = models.ForeignKey(
        'projects.Organization', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='vehicle_transactions',
        verbose_name='Компания'
    )
    date = models.DateField('Дата')
    vehicle_name = models.CharField('Марка / описание авто', max_length=300)
    vin          = models.CharField('VIN номер', max_length=17, blank=True)
    image        = models.ImageField('Фото', upload_to='vehicles/', blank=True, null=True)
    image_passport = models.ImageField('Фото тех. паспорта', upload_to='vehicles/passports/', blank=True, null=True)

    # Откуда машина
    source_block = models.ForeignKey(
        'projects.Block', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='vehicle_source_transactions',
        verbose_name='Объект поступления (блок)'
    )
    source_text = models.CharField(
        'Объект поступления (текст)', max_length=200, blank=True,
        help_text='Заполняется при импорте если блок не распознан'
    )

    # Финансовая часть
    amount_in  = models.DecimalField('Приход',  max_digits=15, decimal_places=2, default=0)
    amount_out = models.DecimalField('Расход',  max_digits=15, decimal_places=2, default=0)

    # Кому и куда ушло
    counterparty = models.CharField('Подрядчик / кому ушло', max_length=300, blank=True)
    target_block = models.ForeignKey(
        'projects.Block', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='vehicle_target_transactions',
        verbose_name='Объект расхода (блок)'
    )
    target_text = models.CharField('Объект расхода (текст)', max_length=200, blank=True)
    purpose     = models.CharField('За что / куда ушло', max_length=300, blank=True)

    is_sold     = models.BooleanField('Продана', default=False)

    notes       = models.TextField('Примечания', blank=True)
    source_file = models.CharField('Файл-источник', max_length=255, blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)
    created_by  = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='vehicles_created', verbose_name='Добавил')
    updated_at  = models.DateTimeField('Изменено', null=True, blank=True)
    updated_by  = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='vehicles_updated', verbose_name='Изменил')

    class Meta:
        verbose_name = 'Операция склада авто'
        verbose_name_plural = 'Операции склада авто'
        ordering = ['-date', '-created_at']

    def __str__(self):
        return f'{self.date} | {self.vehicle_name[:60]}'

    @property
    def loss(self):
        """Разница: приход − расход. 0 если равны, отрицательный = убыток."""
        return self.amount_in - self.amount_out

    @property
    def in_balance(self):
        """Машина числится в балансе (ещё не реализована)."""
        return self.amount_out == 0 and self.amount_in <= 0


class VehicleLog(models.Model):
    """Журнал действий со складом авто: кто, когда и что сделал."""
    ACTIONS = [('create', 'Добавил'), ('update', 'Изменил'), ('sold', 'Статус продажи'),
               ('delete', 'Удалил'), ('import', 'Импорт')]
    transaction  = models.ForeignKey(VehicleTransaction, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name='logs', verbose_name='Операция')
    vehicle_name = models.CharField('Авто (на момент действия)', max_length=300)
    action       = models.CharField('Действие', max_length=10, choices=ACTIONS)
    changes      = models.TextField('Изменения', blank=True)   # строки «Поле: было → стало»
    user         = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name='+', verbose_name='Пользователь')
    created_at   = models.DateTimeField('Когда', auto_now_add=True)

    class Meta:
        verbose_name = 'Действие со складом авто'
        verbose_name_plural = 'История склада авто'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.created_at:%d.%m.%Y %H:%M} {self.get_action_display()} {self.vehicle_name[:40]}'

    @property
    def change_lines(self):
        return [l for l in self.changes.splitlines() if l.strip()]

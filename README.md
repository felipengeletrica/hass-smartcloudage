# SmartCloudAge para Home Assistant

[![Tests](https://github.com/felipengeletrica/hass-smartcloudage/actions/workflows/tests.yml/badge.svg)](https://github.com/felipengeletrica/hass-smartcloudage/actions/workflows/tests.yml)
[![HACS](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2025.8.3%2B-18BCF2.svg)](https://www.home-assistant.io/)
[![Version](https://img.shields.io/badge/version-1.11.0-blue.svg)](https://github.com/felipengeletrica/hass-smartcloudage/releases)

Integração MQTT da **SmartCloudAge** para controle, medição e diagnóstico de controladoras no Home Assistant.

A integração cria entidades para as saídas da controladora, medidores acumulados de água, gás e energia elétrica, contadores genéricos e diagnósticos de sinal Wi-Fi e tempo de atividade. Todo o processamento ocorre pela integração MQTT oficial do Home Assistant.

## Recursos

- Controle de até 16 saídas por controladora.
- Controle de ar-condicionado pelo emissor infravermelho da controladora, com 15 marcas.
- Controle remoto de TV pelo mesmo emissor (beta): Samsung, LG, Sony, Philips e Panasonic.
- Janelas motorizadas e sensores de alarme ou contato nas entradas, inclusive vários sensores infravermelhos NF em série.
- Controladora de demanda (firmware 2.0.15a+): potência, demanda projetada, limite, posto tarifário (inclusive o intermediário da Tarifa Hora Certa, firmware 2.0.19i), estado de cada carga, inclusive fora da rede por consumo acima do declarado (firmware 2.0.17), e eventos para automações.
- Brilho de fitas de LED de 24 V nas saídas PWM1 e PWM2 (firmware 2.0.20 ou 2.0.19j): luz com brilho e transição, e alerta de conflito com o infravermelho.
- Leitura do estado atual das saídas via MQTT.
- Cadastro de medidores de pulsos nos canais 1 a 16.
- Medição acumulada de água e gás em `m³`.
- Medição acumulada de energia elétrica em `kWh`, compatível com o painel de Energia.
- Contadores genéricos com unidade configurável.
- Conversão do contador bruto por fator e offset.
- Sensores de diagnóstico de RSSI e uptime por controladora.
- Sensor **Saúde** por controladora (CBIT, autoavaliação contínua da placa, firmware 2.0.18b+): `ok`, `warning` ou `failure`, com as falhas por nome.
- Origem por agendamento: sensor **Último agendamento**, evento, registro no histórico e atributo em cada saída, para os agendamentos de saída (firmware 2.0.21c+) e de infravermelho (2.0.19e+).
- Alarmes de sinal Wi-Fi ruim ou crítico nos logs.
- Registro da recuperação do sinal sem repetição excessiva.
- Detecção de possível reinicialização pela queda do uptime.
- Sincronização automática do relógio da controladora a cada 5 minutos.
- Configuração pela interface do Home Assistant.
- Traduções em português do Brasil e inglês.
- Testes automatizados com `pytest` e GitHub Actions.

Além da integração residencial e predial, a tecnologia SmartCloudAge foi aplicada a conceitos de ambientes sencientes: automação por presença, iluminação, climatização, controle de acesso, painéis informativos e modos de economia de energia.

## Arquitetura

```mermaid
flowchart LR
    C["Controladora SmartCloudAge"] <-->|MQTT| B["Broker MQTT"]
    B <--> HA["Home Assistant"]
    HA --> E["Saídas e medidores"]
    HA --> D["RSSI e uptime"]
    HA --> P["Painéis e automações"]
```

## Requisitos

- Home Assistant `2025.8.3` ou mais recente.
- Broker MQTT acessível pelo Home Assistant.
- Integração MQTT oficial configurada e funcionando.
- HACS para a instalação recomendada.
- Controladora SmartCloudAge publicando no tópico MQTT configurado.

## Instalação pelo HACS

1. Abra **HACS → Integrações**.
2. No menu, selecione **Repositórios personalizados**.
3. Informe:

   ```text
   https://github.com/felipengeletrica/hass-smartcloudage
   ```

4. Selecione a categoria **Integração** e adicione o repositório.
5. Procure por **SmartCloudAge MQTT** e instale.
6. Reinicie o Home Assistant.
7. Acesse **Configurações → Dispositivos e serviços → Adicionar integração**.
8. Procure por **SmartCloudAge**.

## Instalação manual

Copie a pasta:

```text
custom_components/smartcloudage
```

para:

```text
<configuração_home_assistant>/custom_components/smartcloudage
```

Reinicie o Home Assistant e adicione a integração pela interface.

## Configuração da controladora

Ao adicionar a integração, preencha:

| Campo | Descrição |
|---|---|
| ID do dispositivo | Identificador usado pela controladora no MQTT, por exemplo `controller-01` |
| Quantidade de saídas | Número de saídas criadas no Home Assistant, de 0 a 16 |
| Nome do dispositivo | Nome amigável exibido na interface |
| Configurar medidor | Abre o cadastro de medidores de pulsos |

Use um ID estável e exatamente igual ao informado pela controladora. O comando de saída é publicado em:

```text
CloudAge/<device_id>
```

Os estados e dados de telemetria são recebidos em:

```text
CloudAge/<device_id>/OutTopic/#
```

## Medidores de pulsos

É possível cadastrar vários medidores por controladora, com um medidor por canal.

| Campo | Descrição |
|---|---|
| Canal | Entrada física do contador, entre 1 e 16 |
| Nome | Nome da entidade, por exemplo `Apartamento 201` |
| Tipo | Água, gás, energia elétrica ou contador genérico |
| Fator | Quantidade representada por cada pulso |
| Offset | Valor acumulado anterior à instalação |
| Unidade | Usada pelo contador genérico; água, gás e energia usam unidades nativas |

O valor acumulado é calculado por:

```text
pulsos = (MSB × 65536) + LSB
total  = (pulsos × fator) + offset
```

Exemplo:

```text
MSB = 0
LSB = 208
fator = 0,01
offset = 5,502

total = (208 × 0,01) + 5,502 = 7,582 m³
```

### Tipos e unidades

| Tipo | Classe no Home Assistant | Unidade | Classe de estado |
|---|---|---|---|
| Água | `water` | `m³` | `total_increasing` |
| Gás | `gas` | `m³` | `total_increasing` |
| Energia elétrica | `energy` | `kWh` | `total_increasing` |
| Contador genérico | Sem classe fixa | Configurável | `total_increasing` |

Para garantir estatísticas válidas, a integração força `m³` para água e gás e `kWh` para energia, mesmo que outra unidade tenha sido informada anteriormente.

## Painel de Energia

Depois de cadastrar um medidor como **Energia elétrica**:

1. Reinicie ou recarregue a integração.
2. Aguarde uma nova leitura MQTT válida.
3. Confirme que a entidade possui estado numérico em `kWh`.
4. Acesse **Configurações → Painéis → Energia**.
5. Adicione a entidade em **Dispositivos individuais**.

O Home Assistant pode levar algum tempo para criar a primeira estatística. Caso a entidade não apareça, consulte **Ferramentas do desenvolvedor → Estatísticas**.

## Diagnósticos de comunicação

Cada controladora possui duas entidades de diagnóstico:

- **Sinal Wi-Fi**: intensidade em `dBm`.
- **Uptime**: tempo de atividade informado pela controladora, armazenado em segundos e apresentado pelo Home Assistant como duração.

A leitura de RSSI aceita os campos:

```text
Wifi_db, wifi_db, RSSI ou rssi
```

A leitura de uptime aceita:

```text
uptime, Uptime ou UPTIME
```

### Classificação do sinal

| RSSI | Classificação | Alarme |
|---:|---|---|
| Maior que `-67 dBm` | Bom (`good`) | Não |
| De `-67` até acima de `-75 dBm` | Regular (`fair`) | Não |
| De `-75` até acima de `-85 dBm` | Ruim (`poor`) | Sim, aviso |
| Menor ou igual a `-85 dBm` | Crítico (`critical`) | Sim, erro |

Os atributos do sensor incluem:

```yaml
signal_quality: poor
alarm: true
warning_threshold_dbm: -75
critical_threshold_dbm: -85
```

O log é emitido somente quando a classificação muda. Quando o sinal volta a uma faixa sem alarme, a recuperação também é registrada.

Se o uptime atual for menor que o anterior, a integração registra uma possível reinicialização da controladora.

Para acompanhar os eventos:

```bash
docker compose logs -f homeassistant \
  | grep -Ei "smartcloudage|wifi|rssi|uptime|restarted"
```

## Saúde da controladora (CBIT)

Com firmware 2.0.18b ou mais novo, a controladora se avalia a cada 10 s. A integração cria por controladora o sensor de diagnóstico **Saúde** (`sensor.<controladora>_saude`), com os estados:

| Estado | Significado |
|---|---|
| `ok` | nenhuma falha |
| `warning` | atenção: a placa funciona, mas algo merece olhar |
| `failure` | falha: uma função da placa está comprometida (sistema de arquivos, leitura das entradas ou memória crítica) |

Com firmware antigo o sensor fica desconhecido.

Atributos:

| Atributo | Conteúdo |
|---|---|
| `faults` | falhas ativas por nome (lista abaixo) |
| `fault_mask` | máscara de bits |
| `problem` | `true` fora de `ok` |
| `cfg_inputs`, `cfg_servers` | entradas/servidores que voltaram ao padrão no boot (máscara) |
| `heap` | memória livre (B) |
| `input_scan_failures`, `input_slow` | contadores da leitura das entradas desde o boot |
| `ota_result` | resultado da última OTA que falhou (0: nenhuma) |
| `reset_reason` | motivo do último reinício (`POWERON`, `SW`, `PANIC`, `TASK_WDT`, `BROWNOUT`...) |
| `boots`, `panics`, `watchdogs`, `brownouts` | reinícios contados pela placa |

Os atributos do detalhe chegam com a mensagem `CBIT`. Ela é enviada quando o estado muda e quando a controladora conecta ao broker.

| Falha | Nível | O que indica |
|---|---|---|
| `cfg` | atenção | configuração de entrada ou servidor ilegível no boot, voltou ao padrão |
| `fs` | falha | sistema de arquivos não montado |
| `rtc` | atenção | relógio fora do barramento ou hora inválida |
| `in_scan` | falha | erro na leitura das entradas (I2C), nos últimos 5 min |
| `in_slow` | atenção | entrada lida com atraso, nos últimos 5 min |
| `heap` | atenção / falha | memória livre baixa (< 16 KB / < 8 KB) |
| `demand` | atenção | medidor de entrada da demanda sem pulsos |
| `ota` | atenção | a última atualização falhou |
| `reset` | atenção | reinício anormal (travamento, watchdog ou queda de tensão) na última hora |
| `pbit` | atenção / falha | o teste de partida não deu OK (veja `pbit_faults`) |

O **teste de partida (PBIT)** roda uma vez no boot. A mensagem `PBIT` é enviada ao conectar e acrescenta ao sensor Saúde os atributos:
- `pbit_state`: `ok`, `warning` ou `failure`;
- `pbit_faults`: lista das falhas.
  - Falham a placa: `in_exp_a`/`in_exp_b` (expansores de entrada) e `out_exp_a`/`out_exp_b` (expansores de saída), `fs`, `nvs`, `part` e `enc`.
  - Só pedem atenção: `rtc`, `oled` e `cfg`.
- `pbit_ms`: duração do teste;
- `app_partition`: partição em execução;
- `flash_encrypted`: se o flash está criptografado.

Cada mensagem `CBIT` também dispara o evento `smartcloudage_cbit` (`device_id`, `controller`, `state`, `faults`, `cfg_inputs`, `cfg_servers`). Exemplo de automação:

```yaml
automation:
  - alias: Aviso de saúde da controladora
    trigger:
      - platform: event
        event_type: smartcloudage_cbit
    condition: "{{ trigger.event.data.state != 'ok' }}"
    action:
      - service: notify.notify
        data:
          message: >
            {{ trigger.event.data.controller }}: {{ trigger.event.data.state }}
            ({{ trigger.event.data.faults | join(', ') }})
```

## Exemplo de payload

```json
{
  "message": "PULSE_SENSOR",
  "device": "controller-01",
  "Wifi_db": -72,
  "uptime": 3121,
  "Pulses": [
    {
      "Sensor": 9,
      "lsb": 208,
      "msb": 0
    }
  ]
}
```

Os diagnósticos podem ser atualizados mesmo quando a mensagem não for do tipo `PULSE_SENSOR`, desde que o payload contenha o ID da controladora e os campos de RSSI ou uptime.

## Controle de saídas

Para cada saída configurada, a integração cria uma entidade `switch`. O comando MQTT segue este formato:

```json
{
  "command": 11,
  "type": 1,
  "signature": "controller-01",
  "payload": {
    "id": 1,
    "value": 1
  }
}
```

Onde:

- `id` identifica a saída, começando em 1;
- `value: 1` liga a saída;
- `value: 0` desliga a saída.

## Agendamentos da controladora

Os agendamentos são criados no SCA Command (telas **Agendamentos** e **Agendamentos IR**, manual SCA-MAN-2026-0928) e rodam na própria placa, mesmo sem internet. A integração mostra quando um deles dispara.

| Agendamento | Firmware mínimo | O que a placa informa |
|---|---|---|
| Saídas | 2.0.21c | número, nome, ação, saídas e há quanto tempo disparou |
| Infravermelho | 2.0.19e | número, quadro IR e se o quadro foi aceito para envio |

Com firmware anterior, a saída muda de estado normalmente, mas sem a origem.

**Sensor Último agendamento** (um por controladora): o estado é a data e a hora do último disparo. Atributos:
- `type`: `output` ou `infrared`;
- `schedule`: número do agendamento, o mesmo do SCA Command;
- `schedule_time`: hora na placa;
- `description`: frase pronta, como "Saída 3 ligada pelo agendamento 5 (Portão)";
- nas saídas: `name`, `action` (`on` ou `off`) e `outputs`;
- no infravermelho: `frame`, `name` (nome do comando gravado na placa, como "Split · LG - Ligar") e `ok`. O `ok` indica que a placa aceitou o envio, não que o aparelho recebeu.

**Sensor Último agendamento IR** (um por controladora): os mesmos atributos, só dos agendamentos de infravermelho. Um agendamento de saída não o substitui.

**Atributos de cada saída:** `activated_by` fica em `schedule` quando o último acionamento veio de um agendamento, junto com `schedule`, `schedule_name` e `schedule_time`. Volta a vazio quando a saída muda por outro meio. Depois de reiniciar o Home Assistant, a origem é mantida se a saída continuar no mesmo estado. Vazio significa "outra origem ou não informada".

**Histórico (Atividade):** cada disparo vira um registro com a mesma frase da `description`.

**Evento `smartcloudage_schedule`:** traz `device_id`, `controller` e os mesmos campos do sensor. Exemplo:

```yaml
automation:
  - alias: Aviso de agendamento IR que não saiu
    triggers:
      - trigger: event
        event_type: smartcloudage_schedule
        event_data:
          type: infrared
          ok: false
    actions:
      - action: notify.notify
        data:
          message: >
            {{ trigger.event.data.controller }}: o agendamento IR
            {{ trigger.event.data.schedule }} não foi enviado.
```

Limites:
- Sem conexão com o broker, os disparos das saídas (até 25) ficam guardados e chegam depois, com a hora certa. Os de infravermelho nesse período não são informados.
- O nome do comando IR é perguntado à placa a cada disparo (até 3 s). Sem resposta, vale o último nome conhecido ou só o número do quadro.
- O termostato **não acompanha** os agendamentos IR: a placa informa o comando enviado, não o estado do ar-condicionado.

## Botões e interruptores no dimmer (entradas)

Com firmware **2.0.22a** ou superior, uma entrada da controladora pode comandar o dimmer PWM1/PWM2 (configurado na página Cenários do SCA Command):

- **Dimmer pulsador:** toque curto liga e desliga, segurar ajusta o brilho (o sentido inverte a cada vez), toque duplo vai ao nível escolhido.
- **Dimmer 2 botões:** par de entradas, a ímpar liga e clareia, a par desliga e escurece.
- **Dimmer por interruptor:** interruptor comum; desligar e religar rápido troca o nível (100, 50, 25 %).
- **Botão de cenas:** não aciona nada, só envia os gestos para automações.

A luz do Home Assistant acompanha na hora: depois de cada mudança a placa publica o estado do dimmer (comando 38).

**Evento `smartcloudage_input`:** cada gesto traz `device_id`, `controller`, `input` (1–16), `gesture` (`single`, `double`, `long_start`, `long_end` ou `toggle`), `mode` (`dimmer`, `dimmer_pair`, `dimmer_step` ou `button_events`), `pwm` (lista de canais), `on`, `level` (%) e `age_ms`. Também aparece no histórico (Atividade). Exemplo:

```yaml
automation:
  - alias: Cena cinema no toque duplo da entrada 5
    triggers:
      - trigger: event
        event_type: smartcloudage_input
        event_data:
          input: 5
          gesture: double
    actions:
      - action: scene.turn_on
        target:
          entity_id: scene.cinema
```

## Ar-condicionado por infravermelho

A controladora com emissor infravermelho comanda aparelhos de ar-condicionado como o controle remoto original. Cada aparelho vira um dispositivo próprio no Home Assistant, ligado à controladora, com uma entidade `climate` (termostato) e, quando a marca permite, os interruptores **Display** e **Limpeza**.

Os codificadores são uma tradução direta dos usados no SCA Command (`Commands/Hvac`), que por sua vez seguem a biblioteca IRremoteESP8266: o quadro enviado é bit a bit o mesmo. A suíte de testes confere a saída contra o programa C# em todos os modelos.

Requer firmware **2.0.4e** ou superior (quadros segmentados do comando 32). O emissor SmartBeam fica num dos dois canais da controladora: **PWM1** ou **PWM2**.

O passo a passo completo, com capturas, está no *Home Assistant — Guia de integração* (SCA-MAN-2026-1101), capítulo 7.

### 1. Descubra o protocolo no SCA Command

Antes de cadastrar no Home Assistant, descubra a marca e o modelo de protocolo que o split aceita pela aba **HVAC** do SCA Command (Manual do SCA Command, SCA-MAN-2026-0928, capítulo 9): escolha a **Saída IR** (PWM1 ou PWM2), a **Marca** e o **Modelo**, ligue em Resfriar a 24 °C e veja se o split reage. Se não reagir, troque o modelo e depois a marca: muitos aparelhos usam o protocolo de outro fabricante (um split com etiqueta Samsung, por exemplo, funcionou como LG GE6711AR2853M). Anote marca, modelo e canal que funcionaram.

No Home Assistant, o teste serve só para validar a compatibilidade do que já funcionou no SCA Command.

### 2. Adicione o split

1. Acesse **Configurações → Dispositivos e serviços → SmartCloudAge** e clique na engrenagem **Configurar** da controladora do emissor.
2. No menu **Configurar controladora**, escolha **Adicionar ar-condicionado**.
3. Informe o nome, a **marca** e o **canal PWM** anotados (os dois não vêm pré-marcados) e, se quiser, um sensor de temperatura do ambiente. Clique em **Enviar**.
4. A integração consulta a controladora e confere se o firmware envia os quadros de ar-condicionado. Para cadastrar com a controladora desligada, marque **Cadastrar sem verificar o firmware**.
5. Nas marcas com mais de um protocolo, escolha o modelo do controle remoto e clique em **Enviar**.
6. Valide pelo termostato: ligue em Resfriar a 24 °C, mude para 20 °C, mude a ventilação e desligue, conferindo o split a cada passo.

### 3. Edite um split

1. Na engrenagem **Configurar** da controladora, escolha **Editar ar-condicionado**.
2. Marque o split e clique em **Enviar**.
3. Mude nome, marca, canal ou sensor e clique em **Enviar**; se a marca tiver mais de um protocolo, escolha o modelo. O dispositivo, o termostato e o histórico continuam os mesmos.

Para remover, use **Excluir ar-condicionado** e confirme: o dispositivo do split e as entidades dele são removidos.

### Vários splits

Cadastre um ar-condicionado por aparelho. Vários splits podem usar o mesmo canal quando usam **protocolos diferentes**: cada um responde só ao seu comando. Splits do **mesmo protocolo** ao alcance do mesmo emissor obedecem juntos, porque o infravermelho não tem endereço: use um emissor em PWM1 e outro em PWM2, ou controladoras diferentes.

| Marca | Modelos do controle |
|---|---|
| LG | GE6711AR2853M, AKB75215403 (Dual Inverter) |
| Samsung | AR |
| Daikin | ARC433 |
| Midea / Springer / Carrier | Midea |
| Gree / Elgin | YAW1F, YBOFB, YX1FSF |
| Panasonic | NKE, DKE, JKE, LKE, CKP, RKR |
| Mitsubishi Electric | MSZ |
| Fujitsu | ARRAH2E, ARDB1, ARREB1E, ARJW2, ARRY4, ARREW4E |
| Electrolux | YKR-H/531E, EACM CL/N3 |
| Hitachi | RAR-8P2, RF11T1, RAR-2P2, RAS-35THA6 |
| Toshiba | RAS |
| Coolix (Midea RG57, genéricos) | RG57 |
| TCL | TAC09CHSD, GZ055BE1 |
| Haier | YR-W02, V9014557 A, V9014557 B, KFR-26GW, HSU07-HEA03 |
| Hisense | DG11R2-01 |

### Funcionamento

- Cada mudança envia o **estado completo** (liga/desliga, modo, temperatura, ventilação, aletas e funções), como o controle remoto. Se um comando se perder, o próximo deixa o aparelho no estado mostrado.
- O infravermelho não tem retorno do aparelho. A integração espera só a confirmação da controladora (resposta do comando 32): sem confirmação em 5 segundos, o termostato volta ao estado anterior e a ação mostra erro.
- O termostato oferece só os modos, velocidades e posições de aleta que o protocolo do modelo diferencia. Exemplo: o Hitachi RAR-8P2 não tem modo automático; no Samsung, a velocidade mínima e a baixa são o mesmo código.
- Turbo, econômico, sono e silencioso aparecem como **predefinições** (uma de cada vez), conforme a marca.
- A temperatura atual vem do sensor escolhido no cadastro; o aparelho não a informa.
- Depois de reiniciar, o Home Assistant mostra o último estado enviado, sem transmitir nada.

Comando MQTT publicado em `CloudAge/<device_id>`:

```json
{
  "command": 32,
  "type": 1,
  "signature": "controller-01",
  "payload": {
    "mode": "protocol",
    "frequency": 38000,
    "bit_order": "LSB",
    "one_mark_us": 586,
    "segments": [{"data": "0x02920F000000F0", "nbits": 56, "header_mark_us": 3086}]
  }
}
```

(payload resumido; os campos completos são gerados pelos codificadores em `custom_components/smartcloudage/hvac/`).

## TV por infravermelho (beta)

> **Beta.** Disponível a partir da 1.4.0-beta.1. Os códigos são os conhecidos de cada marca, mas variam por modelo: confira as teclas na sua TV antes de usar em automações.

O mesmo emissor do ar-condicionado comanda a TV como o controle remoto original. Cada TV vira um dispositivo próprio, ligado à controladora, com:

- uma entidade **`remote`**: qualquer tecla pelo nome, em scripts e automações;
- um **botão por tecla**. As do dia a dia (liga/desliga, fonte, mudo, volume, canal, setas, OK, voltar, início e sair) vêm **habilitadas**; números e mídia (play, pausa…) vêm **desabilitados** e podem ser ativados um a um na página do dispositivo, como no controle *Simplificado* e *Completo* do SCA Command.

| Modelo | Protocolo |
|---|---|
| TV Samsung | Samsung 32 bits |
| TV LG | NEC |
| TV Sony | Sony SIRC 12 bits |
| TV Philips (RC-6) | Philips RC-6 (modelos recentes) |
| TV Philips (RC-5) | Philips RC-5 (modelos antigos; sem setas) |
| TV Panasonic | Panasonic (Kaseikyo) |

Os quadros são os mesmos da aba **Controle remoto** do SCA Command: a suíte de testes compara cada tecla de cada modelo com o programa C#. Teste primeiro no SCA Command para saber qual modelo a sua TV aceita.

Requer firmware com o comando infravermelho (32): **2.0.4** ou superior.

### Adicione a TV

1. Em **Configurações → Dispositivos e serviços → SmartCloudAge**, clique em **Configurar** na controladora do emissor.
2. Escolha **Adicionar TV (beta)**.
3. Informe o nome, o **modelo do controle** e o **canal PWM** do emissor e clique em **Enviar**. A integração confere se o firmware tem o comando infravermelho (para cadastrar com a controladora desligada, marque **Cadastrar sem verificar o firmware**).

**Editar TV** troca nome, modelo ou canal mantendo o dispositivo; **Excluir TV** remove o dispositivo e as entidades.

### Teclas no `remote.send_command`

`power`, `power_on`, `power_off`, `input`, `mute`, `volume_up`, `volume_down`, `channel_up`, `channel_down`, `up`, `down`, `left`, `right`, `ok`, `menu`, `home`, `back`, `exit`, `info`, `0` a `9` (ou `digit_0` a `digit_9`), `play`, `pause`, `stop`, `fast_forward`, `rewind`. Maiúsculas, espaços e hífens são ignorados (`Volume Up` = `volume_up`). O atributo `keys` da entidade lista as teclas que o modelo escolhido tem; uma tecla que ele não tem é recusada antes de enviar qualquer coisa.

```yaml
# Canal 12 e aumentar o volume duas vezes
action: remote.send_command
target:
  entity_id: remote.tv_da_sala
data:
  command: ["1", "2", "ok"]
---
action: remote.send_command
target:
  entity_id: remote.tv_da_sala
data:
  command: volume_up
  num_repeats: 2
  delay_secs: 0.4
```

`remote.turn_on` e `remote.turn_off` usam as teclas **Ligar**/**Desligar** quando o modelo tem (Samsung, LG, Sony) e o **Liga/desliga** nos demais. Como o infravermelho não tem retorno, o estado ligado/desligado é o último enviado.

## Janelas motorizadas

Disponível a partir da 1.5.0-beta.1. Janela, persiana, cortina, toldo ou portão com motor de dois sentidos vira uma entidade **`cover`**, com abrir, fechar, parar e ir para uma posição.

O controle é o cenário **Janela elétrica** do firmware (**2.0.9b** ou superior; fim de curso a partir da **2.0.10a**):

- um par de entradas para os botões de parede: **IN 1 abre e IN 2 fecha** (IN 3/IN 4 e assim por diante);
- uma saída por sentido, ligada à bobina da contatora daquele sentido.

O firmware cuida da segurança do motor e vale tanto para o botão quanto para o Home Assistant:

- tempo máximo de motor ligado;
- os dois sentidos nunca ligam juntos;
- 500 ms parado antes de inverter;
- parada no fim de curso;
- saídas desligadas depois de uma queda de energia.

A integração só aciona as saídas da janela (comando 11). Para inverter o sentido, ela primeiro para o motor e espera o tempo morto.

O estado **abrindo / fechando / parada** é o real, vindo das saídas que a controladora publica. A **posição** é estimada pelos tempos de curso, separados para abrir e fechar, como nas covers por tempo do ESPHome, Shelly e Sonoff. A posição é mantida entre reinícios do Home Assistant.

**Sem desvio acumulado:** abrir ou fechar até o fim, pelo painel ou pelo botão de parede, deixa o motor andar até a controladora parar (fim de curso ou tempo máximo). Esse curso completo corrige a posição sozinho.

**Posição perdida:** se a controladora reiniciar (falta de energia) ou o Home Assistant reiniciar com o motor andando, a posição fica desconhecida e uma notificação explica o que fazer. Ir para uma posição fica bloqueado até um curso completo; abrir e fechar continuam funcionando.

### Adicione a janela

1. Em **Configurações → Dispositivos e serviços → SmartCloudAge**, clique em **Configurar** na controladora.
2. Escolha **Adicionar janela motorizada**.
3. Informe o nome, o par de entradas, o tipo (janela, persiana, cortina…) e os **tempos para abrir e para fechar**. Se não souber, deixe o padrão e use **Calibrar curso**.
4. Em **Saídas da janela**, escolha uma opção:
   - **Ler da controladora**: usa o cenário já gravado (pelo SCA Command) e confere se as duas entradas estão como Janela elétrica, cada uma com a sua saída.
   - **Configurar as entradas na controladora agora**: grava as duas entradas como Janela elétrica com as saídas informadas e tempo máximo = maior tempo de curso com 20 % de folga (no mínimo 5 s), como recomenda o Manual do produto. O debounce e a inversão que as entradas já tinham são mantidos.
   - **Cadastrar sem consultar a controladora**: só registra, com as saídas informadas.

### Calibre os tempos de curso

Como no Shelly, a calibração mede os dois sentidos. No dispositivo da janela há dois botões:

1. **Calibrar curso**: a janela fecha até a controladora parar o motor (0 %) e **espera**.
2. **Fim do curso**: a janela **abre** medindo o tempo. Toque de novo em **Fim do curso** quando ela estiver totalmente aberta (ou aperte o botão de parede; com fim de curso instalado, a parada é automática). Ela para e **espera**.
3. **Fim do curso**: a janela **fecha** medindo o tempo. Toque de novo quando ela estiver totalmente fechada. Ela termina fechada.

Depois de cada parada, a janela **só volta a se mover quando você toca em Fim do curso**: o botão de parede não distingue uma parada de emergência do fim do curso, então uma interrupção nunca é seguida de movimento automático. Sem toque em 5 minutos, a calibração é cancelada.

Os tempos medidos são salvos e uma notificação mostra o resultado. **Parar** cancela a calibração sem mudar nada. Se o tempo máximo de segurança da controladora acabar antes do fim do curso, a medida é recusada: aumente o tempo do cenário Janela no SCA Command e calibre de novo.

**Segurança:** ao iniciar, uma notificação pede para acompanhar visualmente, sem pessoas, animais ou objetos no caminho, e lembra que **Parar** interrompe na hora. No painel, ponha uma confirmação com esse aviso no botão (`tap_action.confirmation`). Só **administradores** do Home Assistant podem calibrar: o botão acionado por outro usuário é recusado como não autorizado. Automações e scripts, que não têm usuário, podem.

```yaml
# Abrir até a metade
action: cover.set_cover_position
target:
  entity_id: cover.janela_da_sala
data:
  position: 50
```

## Sensores de alarme e contato

Disponível a partir da 1.6.0. Um sensor ligado numa entrada da controladora vira uma entidade
**`binary_sensor`**: sensor infravermelho de alarme (IVP), reed de porta ou janela, detector de fumaça ou outro
contato seco.

O sensor infravermelho de alarme é alimentado em **12 Vdc** e tem saída a relé **NF**: fechado em repouso, abre ao
detectar movimento. Como o contato é NF, **vários sensores em série** na mesma entrada formam uma zona, e basta um
detectar para o sensor ligar. Fio rompido ou sensor sem energia também abrem o laço e ligam o sensor. A ligação está
no Manual do produto, seção 11.17.

| Contato | Repouso | Sensor ligado quando |
|---|---|---|
| NF (IVP de alarme, laço em série) | contato fechado | o contato abre: movimento, fio rompido ou sensor sem energia |
| NA (reed, botão) | contato aberto | o contato fecha |

O estado vem da mensagem `INPUT_STATUS`, com o nível real do borne. A controladora só publica quando uma entrada
muda e não existe comando para ler as entradas: depois de cadastrar, o sensor fica **desconhecido** até a primeira
mudança. Depois disso, ele guarda o último estado quando o Home Assistant reinicia.

### Adicione o sensor

1. Abra **Configurações → Dispositivos e serviços → SmartCloudAge → Configurar**.
2. Escolha **Adicionar sensor de alarme ou contato**.
3. Preencha nome, entrada, contato (**NF** para o IVP de alarme), tipo (**Movimento**, Porta, Janela, Fumaça...) e
   quantos sensores estão em série.
4. Em **Cenário na controladora**, escolha:
   - **Manter o cenário da entrada**: não altera nada; use quando a entrada já foi configurada no SCA Command;
   - **Só monitorar (Não usada)**: grava a entrada sem cenário; só o Home Assistant reage, bom para alarme que se
     arma e se desarma por automação;
   - **Acionar uma saída (Sensor de presença)**: grava Sensor de presença com Inverter no contato NF, a saída da
     sirene ou luz e o tempo depois do último movimento (30 s, como a aplicação **Sensor de alarme NF** do SCA
     Command). A sirene funciona mesmo sem o Home Assistant. Exige firmware 2.0.4b ou superior.

A entrada não pode ser de uma janela motorizada nem de outro sensor. Excluir o sensor no Home Assistant não altera o
cenário gravado na controladora.

### Alarme com o Home Assistant

Com a entrada em **Só monitorar**, a lógica fica no Home Assistant: por exemplo, a integração **Manual Alarm Control
Panel** arma e desarma, e uma automação liga a sirene e envia a notificação quando o sensor de movimento ligar com o
alarme armado. Os atributos `input`, `contact`, `sensors_in_series` e `contact_closed` mostram a entrada, o tipo de
contato e o nível atual do borne.

## Controladora de demanda

Disponível a partir da 1.6.0; o estado **fora da rede (excesso)** a partir da 1.7.0; o posto **intermediário** a partir da 1.9.0. A controladora de demanda roda na
própria placa (comando 35, firmware **2.0.15a** ou superior; recomendado **2.0.17**): projeta a demanda média da
janela de 15 min e desliga ou religa cargas para não passar do limite. A configuração (limite, tarifa, cargas,
prioridades, tolerância) é feita no **SCA Command** (1.5.40-beta ou superior para a Tarifa Hora Certa); o Home Assistant mostra o estado e permite ajustes
simples.

Não há cadastro: a integração pergunta a cada controladora pelo comando 35 e cria as entidades das que respondem com
pelo menos uma carga. Depois de reiniciar o Home Assistant, as entidades podem ficar **indisponíveis** por até 5 min,
até a próxima consulta. O estado é lido a cada 15 s e também pelas respostas e eventos que passam no broker,
inclusive os do SCA Command.

### Entidades

| Entidade | Tipo | O que mostra |
|---|---|---|
| Controle de demanda | `switch` | liga e desliga o controle |
| Partida escalonada | `switch` | liga as cargas uma por vez ao ligar, gravar ou reiniciar |
| Limite de demanda | `number` | limite em kW (só com tarifa fixa) |
| Demanda: potência agora | `sensor` | potência medida agora |
| Demanda projetada | `sensor` | média projetada para o fim da janela; atributos `percent_of_limit`, `window_energy_wh`, `window_elapsed_s`, `window_s` |
| Limite de demanda agora | `sensor` | limite em vigor; atributos `contract_w`, `time_valid`, `holiday`, `mode` |
| Posto tarifário | `sensor` | `peak`, `intermediate` (Tarifa Hora Certa), `offpeak`, `safe` (relógio inválido) ou `legacy` (tarifa fixa) |
| Cargas cortadas | `sensor` | quantas cargas a controladora desligou; atributos `loads`, `excess_loads`, `fault`, `events` |
| Demanda: falha de medição | `binary_sensor` | medidor de entrada parado |
| *carga* potência | `sensor` | potência medida da carga; atributos `output`, `meter_input`, `registered_power_w`, `priority`, `tolerance_pct` |
| *carga* estado | `sensor` | estado da carga (tabela abaixo) |

| Estado da carga | Significado |
|---|---|
| `on` / `off` | ligada / desligada |
| `shed` | cortada pela controladora para não passar do limite |
| `excess` | **fora da rede por excesso**: o medidor da carga marcou acima da potência declarada mais a tolerância por 30 s, e ela fica fora 15 min, mesmo com a demanda abaixo do limite (firmware 2.0.17b+) |
| `override` | religada à mão: fica ligada até o fim da janela |
| `starting` | esperando a partida escalonada |
| `protected` | prioridade 0: medida, nunca cortada |
| `unknown` | estado das saídas ainda não recebido |

### Eventos

Cada ação da controladora dispara o evento **`smartcloudage_demand`**, com `device_id`, `controller`, `event`, `out` e
`load` (nome da carga). Valores de `event`: `shed`, `restore`, `max_off`, `fault_on`, `override`, `start`,
`start_held`, `over` (saiu por excesso), `over_end` (fim do tempo fora), `fault`, `fault_cleared`, `config`,
`enabled`, `disabled`, `cleared`, `rot_start`, `rot_next`, `rot_skip` (rodízio, firmware 2.0.19a), `block_start` e
`block_end` (posto totalmente cortado da Tarifa Hora Certa, firmware 2.0.19i).

Exemplo: avisar quando uma carga sair da rede por consumo acima do declarado.

```yaml
automation:
  - alias: Carga acima do declarado
    triggers:
      - trigger: event
        event_type: smartcloudage_demand
        event_data:
          event: over
    actions:
      - action: notify.notify
        data:
          message: "{{ trigger.event.data.load }} passou do declarado e saiu da rede por 15 min."
```

Mudar o limite ou a partida escalonada pelo Home Assistant grava a configuração lida da placa com só esse campo
alterado: tolerância, tempos de excesso e as demais cargas ficam como estavam. Gravar desliga as saídas das cargas, e
elas voltam pela partida escalonada.

## Fita de LED (brilho PWM)

Disponível a partir da 1.10.0, com firmware **2.0.20** (ou a Alpha 2.0.19j) ou superior. As saídas **PWM1** (GPIO 26) e **PWM2**
(GPIO 23) controlam o brilho de fitas de LED de 24 V pelos drivers da placa (comando 38).

> [!CAUTION]
> **NO MÁXIMO 24 V E 500 mA POR SAÍDA PWM.** Cada saída PWM suporta no máximo 500 mA (cerca de 12 W de fita em 24 V),
> com carga de no máximo 24 V. Acima de 500 mA, ligue a fita pelo **amplificador de PWM da SmartCloudAge**. Ligar
> diretamente na saída uma fita acima de 500 mA, ou alimentada com mais de 24 V, **poderá danificar o equipamento**.

A saída aparece no Home Assistant quando está em **modo Brilho**, o que se escolhe no SCA Command (aba **Brilho PWM**,
botão **Usar como brilho**) ou pelo comando 38. A integração consulta cada controladora e cria as entidades das saídas
em modo Brilho.

O item **Fita de LED (brilho PWM)** do menu **Configurar controladora** (1.11.0) aparece sempre. Ele lê a placa na hora e
mostra o estado da PWM1 e da PWM2: livre (o infravermelho pode usar) ou modo Brilho, com o nível e a luz criada. Se
nenhuma saída estiver em modo Brilho, ele avisa que antes é preciso configurar no SCA Command. Se uma saída já estiver
em modo Brilho e a luz ainda não existir, ele cria a luz na hora, sem esperar a próxima consulta (até 5 min). Depois de reiniciar o Home Assistant, elas voltam em cerca de 30 s. O estado é lido a cada 30 s, logo
depois de cada comando e ao fim de cada transição.

### Entidades

| Entidade | Tipo | O que mostra |
|---|---|---|
| Fita LED PWM*n* | `light` | liga, desliga e ajusta o brilho, com `transition` (até 60 s). Atributos `gpio`, `level_pct` (nível escolhido), `now_pct` (nível no pino, muda durante a transição), `duty`, `duty_max`, `frequency_hz`, `curve`, `restore`, `owner`, `conflict`, `ir_frames`, `ir_refused`, `last_error` |
| PWM*n*: conflito com o IR | `binary_sensor` (problema) | ligado quando a placa informa um conflito entre o infravermelho e o brilho; atributos `conflict`, `gpio`, `ir_frames`, `ir_refused`, `reboot_pending` |

Desligar guarda o último nível, e ligar sem brilho volta a ele. A luz fica **indisponível** enquanto o infravermelho
ocupa a saída (é preciso reiniciar a placa). Quando a saída sai do modo Brilho, a luz e o sensor de conflito dela são
removidos (1.11.0; antes ficavam indisponíveis).

### Conflito com o infravermelho

O infravermelho e o brilho usam os mesmos pinos. A PWM2 (GPIO 23) é o emissor padrão do infravermelho, e um quadro
sem GPIO definido usa essa saída.

| `conflict` | Significado |
|---|---|
| `ir_owned` | o infravermelho tomou a saída desde o boot; o modo Brilho vale depois de reiniciar a placa |
| `ir_frames` | há quadros de IR gravados nesse GPIO, e eles não transmitem enquanto a saída for de brilho |
| `ir_refused` | um envio de IR para essa saída foi recusado (ex. um split configurado no mesmo GPIO) |

Ar-condicionado ou TV por infravermelho configurados num GPIO em modo Brilho deixam de funcionar: use o outro GPIO
no emissor, ou libere a saída.

```yaml
type: tile
entity: light.controller_01_pwm2_fita_led
name: Fita LED
features:
  - type: light-brightness
```

## Exemplo de painel

```yaml
type: grid
columns: 2
square: false
cards:
  - type: tile
    entity: switch.controller_01_output_1
    name: Iluminação
  - type: tile
    entity: sensor.controller_01_sinal_wi_fi
    name: Sinal Wi-Fi
  - type: tile
    entity: sensor.controller_01_uptime
    name: Tempo ligado
  - type: tile
    entity: sensor.apartamento_201
    name: Consumo acumulado
```

Os IDs reais das entidades dependem do alias e dos nomes informados no cadastro. Confirme-os em **Configurações → Dispositivos e serviços → Entidades**.

## Atualização local

Para atualizar o repositório local:

```bash
git switch main
git pull --ff-only origin main
```

Se houver alterações locais:

```bash
git status
git stash push -u -m "alterações locais antes da atualização"
git pull --ff-only origin main
git stash pop
```

Depois, reinicie o Home Assistant:

```bash
docker compose restart homeassistant
```

## Desenvolvimento e testes

Crie um ambiente virtual e instale as dependências:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements_test.txt
```

Execute a suíte:

```bash
pytest -v --cov=custom_components.smartcloudage --cov-report=term-missing
```

Os testes cobrem:

- fluxo de configuração;
- validação de fator e canais duplicados;
- cálculo por pulsos, fator e offset;
- reconstrução do contador de 32 bits;
- classes e unidades de água, gás e energia;
- identidade de dispositivos e entidades;
- sincronização RTC;
- classificação e transições de RSSI;
- recuperação do sinal;
- detecção de reinicialização por uptime;
- codificadores de ar-condicionado, comparados com a saída do SCA Command (`tests/fixtures/hvac_golden.tsv`);
- termostato, confirmação do comando 32 e cadastro de ar-condicionado;
- controladora de demanda: decodificação do comando 35 e do `DEMAND_STATUS`, estados das cargas (inclusive `excess`), entidades e gravação do limite;
- agendamentos de saída e de infravermelho: decodificação, sensor, evento, histórico e origem das saídas.

Para regenerar a referência, rode no repositório do SCA Command `tools/ir-verify/gen_vectors.py` e o programa `tools/ir-verify/runner` (.NET 8) e junte cada vetor à linha correspondente da saída, separados por tabulação.

O workflow em `.github/workflows/tests.yml` executa os testes automaticamente em pushes para `main` e em pull requests.

## Solução de problemas

### A integração não aparece

- Confirme que a pasta está em `custom_components/smartcloudage`.
- Verifique se o `manifest.json` está dentro dessa pasta.
- Reinicie o Home Assistant.
- Consulte os logs por erros de carregamento.

### As entidades estão indisponíveis

- Confirme que a integração MQTT está conectada.
- Verifique se o `device_id` corresponde ao usado no tópico.
- Aguarde uma nova publicação da controladora.
- Inspecione os tópicos com uma ferramenta MQTT.
- Se a controladora tem chave de criptografia, veja **Configurações › Reparos**.

### O medidor não atualiza

- Confirme que `message` é `PULSE_SENSOR`.
- Verifique se `Pulses` contém o canal cadastrado.
- Confira se `lsb` e `msb` são numéricos.
- Certifique-se de que o fator é maior que zero.

### O sensor de RSSI ou uptime não aparece

- Atualize para a versão `1.2.0` ou mais recente.
- Recarregue a integração.
- Aguarde um payload com um dos nomes de campo aceitos.
- Abra o dispositivo e habilite a visualização das entidades de diagnóstico.

### O painel de Energia não aceita o sensor

- Confirme que o medidor foi cadastrado como **Energia elétrica**.
- Verifique se a unidade é `kWh`.
- Confirme `device_class: energy` e `state_class: total_increasing`.
- Consulte os erros em **Ferramentas do desenvolvedor → Estatísticas**.

## Criptografia das mensagens MQTT (opcional)

Com firmware `2.0.26a` ou superior, a controladora pode criptografar tudo o que publica e aceitar só comandos com a mesma chave. Sem chave, as mensagens continuam em JSON aberto, como nas versões anteriores.

1. Gere e grave a chave **primeiro na controladora**: no SCA (☰ › Chaves MQTT, no modo admin) ou na página de configuração da placa. Copie a chave.
2. No Home Assistant, abra **Configurações › Dispositivos e serviços › SmartCloudAge › Configurar › Criptografia MQTT (chave)** e cole a mesma chave.

- Entre os dois passos as entidades não recebem dados. Se a chave faltar, for outra ou a placa estiver sem chave, o motivo aparece em **Configurações › Reparos**.
- Para voltar ao JSON aberto, remova a chave na controladora e depois marque **Remover a chave** nessa mesma tela.
- A mesma chave pode ser usada em várias controladoras; informe-a em cada uma.
- A chave salva não é mostrada de novo. Ela fica **sem criptografia** na configuração do Home Assistant (`.storage`) e nos backups: proteja os dois.

## Segurança

- Não exponha o broker MQTT diretamente à internet.
- Utilize autenticação e restrinja os tópicos por usuário.
- Mantenha Home Assistant, broker, integração e firmware atualizados.
- Use uma rede local ou VPN para acesso remoto.
- Não publique credenciais, endereços internos ou payloads sensíveis em issues.

## Estrutura do projeto

```text
hass-smartcloudage/
├── .github/workflows/tests.yml
├── custom_components/smartcloudage/
│   ├── __init__.py
│   ├── air_conditioner.py
│   ├── button.py          # teclas da TV (beta)
│   ├── climate.py
│   ├── config_flow.py
│   ├── envelope.py        # mensagens criptografadas: formato, sessão e contadores
│   ├── hvac/              # codificadores IR de ar-condicionado
│   ├── manifest.json
│   ├── logbook.py         # agendamentos no histórico
│   ├── remote.py          # controle remoto da TV (beta)
│   ├── schedule.py        # agendamentos que dispararam na placa
│   ├── secure_mqtt.py     # MQTT da integração: abre e criptografa quando há chave
│   ├── sensor.py
│   ├── switch.py
│   ├── tv_codes.py        # códigos e quadros IR das TVs (beta)
│   ├── tv_remote.py
│   ├── strings.json
│   └── translations/
├── tests/
├── hacs.json
├── pyproject.toml
└── requirements_test.txt
```

## Suporte e contato

- Site: [smartcloudage.net.br](https://smartcloudage.net.br/)
- Issues: [GitHub Issues](https://github.com/felipengeletrica/hass-smartcloudage/issues)

## Licença

Consulte os arquivos do repositório para verificar os termos de licença aplicáveis antes de redistribuir ou incorporar o código em outros projetos.

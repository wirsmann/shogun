## Merge WebGrab and generated game listings with the raw vendor EPG.
param([switch]$ReportOnly)

$EPGSource = "\\ragnar\f\wwwroot\EPGStrong.xml"
$GeneratedGameEPGSource = Join-Path $PSScriptRoot "EPG.xml"

$mytemp = "\\ragnar\f\Temp\mytemp.xml"
$EPG = "\\ragnar\f\wwwroot\EPG.xml"
$tempDirectory = "\\ragnar\f\Temp"
$outputDirectory = Split-Path -Parent $EPG

if (-not $ReportOnly -and -not (Test-Path -LiteralPath $EPGSource)) {
	throw "EPG source not found: $EPGSource"
}
if (-not (Test-Path -LiteralPath $tempDirectory)) {
	throw "EPG temp directory not found: $tempDirectory"
}
if (-not $ReportOnly -and -not (Test-Path -LiteralPath $outputDirectory)) {
	throw "EPG output directory not found: $outputDirectory"
}
if (-not $ReportOnly -and -not (Test-Path -LiteralPath $GeneratedGameEPGSource -PathType Leaf)) {
	throw "Generated game EPG source not found: $GeneratedGameEPGSource"
}


$listsCount = 55
$encoding = New-Object System.Text.UTF8Encoding($false)
$duplicateReport = Join-Path $PSScriptRoot "WebGrabDuplicates.csv"
$duplicateGroups = New-Object 'System.Collections.Generic.Dictionary[string,object]' ([System.StringComparer]::Ordinal)

function Get-DuplicateGroupKey {
	param([string[]]$Values)

	$builder = New-Object System.Text.StringBuilder
	foreach ($value in $Values) {
		$normalizedValue = if ($null -eq $value) { "" } else { $value }
		[void]$builder.Append($normalizedValue.Length).Append(":").Append($normalizedValue)
	}
	return $builder.ToString()
}

function Add-WebGrabOccurrence {
	param(
		[System.Collections.Generic.Dictionary[string,object]]$Groups,
		[string]$Key,
		[string]$DuplicateType,
		[string]$ChannelId,
		[string]$ChannelName,
		[string]$Start,
		[string]$Stop,
		[string]$Title,
		[string]$FragmentName
	)

	if (-not $Groups.ContainsKey($Key)) {
		$sourceCounts = New-Object 'System.Collections.Generic.Dictionary[string,int]' ([System.StringComparer]::Ordinal)
		$Groups.Add($Key, [PSCustomObject]@{
			DuplicateType = $DuplicateType
			ChannelId = $ChannelId
			ChannelName = $ChannelName
			Start = $Start
			Stop = $Stop
			Title = $Title
			Occurrences = 0
			SourceCounts = $sourceCounts
		})
	}

	$group = $Groups[$Key]
	$group.Occurrences++
	if ($group.SourceCounts.ContainsKey($FragmentName)) {
		$group.SourceCounts[$FragmentName]++
	} else {
		$group.SourceCounts.Add($FragmentName, 1)
	}
}

if ($ReportOnly) {
	Write-Host "Report-only mode: scanning existing WebGrab fragments without refreshing or rebuilding EPG.xml."
} else {
	Write-Host "Refreshing $listsCount EPG fragments from WebGrab..."
	for ($i = 1; $i -le $listsCount; $i++) {
		$source = "\\ragnar\f\WebGrabFiles\list$($i)\guide.xml"
		$dest = Join-Path $tempDirectory "temp$($i).xml"
		if (Test-Path -LiteralPath $source) {
			Get-Content $source | Select-Object -SkipLast 1 | Set-Content $mytemp -Encoding UTF8
			Get-Content $mytemp | Select-Object -Skip 2 | Set-Content $dest -Encoding UTF8
			Remove-Item $mytemp -ErrorAction SilentlyContinue
		} else {
			Write-Host "Skipping missing source: $source" -ForegroundColor Yellow
		}
	}
}

$fragmentFiles = @(Get-ChildItem -LiteralPath $tempDirectory -Filter "temp*.xml" -File -ErrorAction SilentlyContinue |
	Sort-Object Name)
$webGrabChannelIds = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
$fragmentContents = New-Object 'System.Collections.Generic.List[object]'

Write-Host "Scanning $($fragmentFiles.Count) temp fragments for WebGrab channel IDs..."
$channelPattern = '<channel\b(?<attributes>[^>]*)>(?<body>.*?)</channel\s*>'
$programmePattern = '<programme\b(?<attributes>[^>]*)>(?<body>.*?)</programme\s*>'
$attributeValuePattern = '\b{0}\s*=\s*["''](?<value>[^"'']*)["'']'
$singleline = [System.Text.RegularExpressions.RegexOptions]::Singleline
foreach ($fragmentFile in $fragmentFiles) {
	$fragmentText = [System.IO.File]::ReadAllText($fragmentFile.FullName)
	if ([string]::IsNullOrWhiteSpace($fragmentText)) {
		continue
	}
	if (-not [System.Text.RegularExpressions.Regex]::IsMatch($fragmentText, '<(?:channel|programme)\b')) {
		continue
	}

	foreach ($match in [System.Text.RegularExpressions.Regex]::Matches(
		$fragmentText, '<channel\b[^>]*\bid="([^"]+)"'
	)) {
		[void]$webGrabChannelIds.Add($match.Groups[1].Value)
	}

	foreach ($match in [System.Text.RegularExpressions.Regex]::Matches($fragmentText, $channelPattern, $singleline)) {
		$attributes = $match.Groups["attributes"].Value
		$idMatch = [System.Text.RegularExpressions.Regex]::Match(
			$attributes, ($attributeValuePattern -f "id")
		)
		if (-not $idMatch.Success) { continue }

		$channelId = [System.Net.WebUtility]::HtmlDecode($idMatch.Groups["value"].Value)
		$channelName = ""
		$nameMatch = [System.Text.RegularExpressions.Regex]::Match(
			$match.Groups["body"].Value, '<display-name\b[^>]*>(?<value>.*?)</display-name\s*>', $singleline
		)
		if ($nameMatch.Success) {
			$channelName = [System.Net.WebUtility]::HtmlDecode(
				[System.Text.RegularExpressions.Regex]::Replace($nameMatch.Groups["value"].Value, '<[^>]+>', '')
			)
		}
		$key = Get-DuplicateGroupKey @("channel", $channelId)
		Add-WebGrabOccurrence -Groups $duplicateGroups -Key $key -DuplicateType "Channel" `
			-ChannelId $channelId -ChannelName $channelName -Start "" -Stop "" -Title "" `
			-FragmentName $fragmentFile.Name
	}

	foreach ($match in [System.Text.RegularExpressions.Regex]::Matches($fragmentText, $programmePattern, $singleline)) {
		$attributes = $match.Groups["attributes"].Value
		$channelMatch = [System.Text.RegularExpressions.Regex]::Match(
			$attributes, ($attributeValuePattern -f "channel")
		)
		$startMatch = [System.Text.RegularExpressions.Regex]::Match(
			$attributes, ($attributeValuePattern -f "start")
		)
		$stopMatch = [System.Text.RegularExpressions.Regex]::Match(
			$attributes, ($attributeValuePattern -f "stop")
		)
		if (-not $channelMatch.Success -or -not $startMatch.Success -or -not $stopMatch.Success) { continue }

		$channelId = [System.Net.WebUtility]::HtmlDecode($channelMatch.Groups["value"].Value)
		$start = [System.Net.WebUtility]::HtmlDecode($startMatch.Groups["value"].Value)
		$stop = [System.Net.WebUtility]::HtmlDecode($stopMatch.Groups["value"].Value)
		$title = ""
		$titleMatch = [System.Text.RegularExpressions.Regex]::Match(
			$match.Groups["body"].Value, '<title\b[^>]*>(?<value>.*?)</title\s*>', $singleline
		)
		if ($titleMatch.Success) {
			$title = [System.Net.WebUtility]::HtmlDecode(
				[System.Text.RegularExpressions.Regex]::Replace($titleMatch.Groups["value"].Value, '<[^>]+>', '')
			)
		}
		$key = Get-DuplicateGroupKey @("programme", $channelId, $start, $stop, $title)
		Add-WebGrabOccurrence -Groups $duplicateGroups -Key $key -DuplicateType "Programme" `
			-ChannelId $channelId -ChannelName "" -Start $start -Stop $stop -Title $title `
			-FragmentName $fragmentFile.Name
	}

	$fragmentContents.Add([PSCustomObject]@{ Name = $fragmentFile.Name; Text = $fragmentText })
}

$duplicateRows = @(
	foreach ($group in $duplicateGroups.Values) {
		if ($group.Occurrences -lt 2) { continue }
		$fragments = @(
			foreach ($name in $group.SourceCounts.Keys | Sort-Object) {
				"$name ($($group.SourceCounts[$name]))"
			}
		) -join "; "
		[PSCustomObject]@{
			DuplicateType = $group.DuplicateType
			ChannelId = $group.ChannelId
			ChannelName = $group.ChannelName
			Start = $group.Start
			Stop = $group.Stop
			Title = $group.Title
			Occurrences = $group.Occurrences
			Fragments = $fragments
		}
	}
)
$duplicateReportLines = if ($duplicateRows.Count) {
	@($duplicateRows | Sort-Object DuplicateType, ChannelId, Start, Title | ConvertTo-Csv -NoTypeInformation)
} else {
	@('"DuplicateType","ChannelId","ChannelName","Start","Stop","Title","Occurrences","Fragments"')
}
[System.IO.File]::WriteAllLines($duplicateReport, [string[]]$duplicateReportLines, $encoding)
$duplicateChannelCount = @($duplicateRows | Where-Object DuplicateType -eq "Channel").Count
$duplicateProgrammeCount = @($duplicateRows | Where-Object DuplicateType -eq "Programme").Count
Write-Host "Wrote $duplicateChannelCount duplicate channel ID group(s) and $duplicateProgrammeCount duplicate programme group(s) to $duplicateReport."

if ($ReportOnly) {
	Write-Host "Report-only mode complete; EPG.xml was not modified."
	return
}

Write-Host "Loading EPGStrong.xml and preferring WebGrab for $($webGrabChannelIds.Count) channel IDs..."
$localDocument = New-Object System.Xml.XmlDocument
$localDocument.PreserveWhitespace = $true
$localDocument.XmlResolver = $null
$localDocument.Load($EPGSource)
$localRoot = $localDocument.DocumentElement
$gameDocument = New-Object System.Xml.XmlDocument
$gameDocument.PreserveWhitespace = $true
$gameDocument.Load($GeneratedGameEPGSource)

$outputDocument = New-Object System.Xml.XmlDocument
$xmlDeclaration = $outputDocument.CreateXmlDeclaration("1.0", "UTF-8", $null)
$outputDocument.AppendChild($xmlDeclaration) | Out-Null
$outputRoot = $outputDocument.CreateElement("tv")
foreach ($attribute in $localRoot.Attributes) {
	$outputRoot.SetAttribute($attribute.Name, $attribute.Value)
}
$outputDocument.AppendChild($outputRoot) | Out-Null

$channelIds = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
$programmeKeys = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)

function Add-EpgNode {
	param(
		[System.Xml.XmlElement]$Node,
		[System.Xml.XmlElement]$TargetRoot,
		[System.Xml.XmlDocument]$TargetDocument,
		[System.Collections.Generic.HashSet[string]]$ChannelIds,
		[System.Collections.Generic.HashSet[string]]$ProgrammeKeys
	)

	if ($Node.Name -eq "channel") {
		$channelId = $Node.GetAttribute("id")
		if ($channelId -and $ChannelIds.Add($channelId)) {
			$TargetRoot.AppendChild($TargetDocument.ImportNode($Node, $true)) | Out-Null
		}
		return
	}

	if ($Node.Name -eq "programme") {
		$channelId = $Node.GetAttribute("channel")
		$start = $Node.GetAttribute("start")
		$stop = $Node.GetAttribute("stop")
		$titleNode = $Node.SelectSingleNode("title")
		$title = if ($titleNode) { $titleNode.InnerText } else { "" }
		$key = Get-DuplicateGroupKey @("programme", $channelId, $start, $stop, $title)

		if ($ProgrammeKeys.Add($key)) {
			$TargetRoot.AppendChild($TargetDocument.ImportNode($Node, $true)) | Out-Null
		}
	}
}

$webGrabChannelIds.Clear()
Write-Host "Merging $($fragmentContents.Count) WebGrab fragments with XML DOM..."
foreach ($fragment in $fragmentContents) {
	$fragmentDocument = New-Object System.Xml.XmlDocument
	$fragmentDocument.PreserveWhitespace = $true
	try {
		$fragmentDocument.LoadXml("<root>$($fragment.Text)</root>")
	} catch {
		Write-Warning "Skipping invalid EPG fragment: $($fragment.Name): $($_.Exception.Message)"
		continue
	}

	foreach ($node in $fragmentDocument.DocumentElement.ChildNodes) {
		if ($node -isnot [System.Xml.XmlElement]) { continue }
		if ($node.Name -eq "channel") {
			$channelId = $node.GetAttribute("id")
			if ($channelId) { [void]$webGrabChannelIds.Add($channelId) }
		}
		Add-EpgNode -Node $node -TargetRoot $outputRoot -TargetDocument $outputDocument `
			-ChannelIds $channelIds -ProgrammeKeys $programmeKeys
	}
}

$gameChannelCount = 0
$gameProgrammeCount = 0
foreach ($node in $gameDocument.DocumentElement.ChildNodes) {
	if ($node -isnot [System.Xml.XmlElement]) { continue }
	if ($node.Name -eq "channel" -and $node.GetAttribute("id").StartsWith("game.", [System.StringComparison]::OrdinalIgnoreCase)) {
		$gameChannelCount++
		Add-EpgNode -Node $node -TargetRoot $outputRoot -TargetDocument $outputDocument `
			-ChannelIds $channelIds -ProgrammeKeys $programmeKeys
		continue
	}
	if ($node.Name -eq "programme" -and $node.GetAttribute("channel").StartsWith("game.", [System.StringComparison]::OrdinalIgnoreCase)) {
		$gameProgrammeCount++
		Add-EpgNode -Node $node -TargetRoot $outputRoot -TargetDocument $outputDocument `
			-ChannelIds $channelIds -ProgrammeKeys $programmeKeys
	}
}
Write-Host "Added $gameChannelCount generated game channels and $gameProgrammeCount programmes."

$removedStrongChannels = 0
$removedStrongProgrammes = 0
foreach ($node in $localRoot.ChildNodes) {
	if ($node -isnot [System.Xml.XmlElement]) { continue }
	if ($node.Name -eq "channel" -and $webGrabChannelIds.Contains($node.GetAttribute("id"))) {
		$removedStrongChannels++
		continue
	}
	if ($node.Name -eq "programme" -and $webGrabChannelIds.Contains($node.GetAttribute("channel"))) {
		$removedStrongProgrammes++
		continue
	}
	Add-EpgNode -Node $node -TargetRoot $outputRoot -TargetDocument $outputDocument `
		-ChannelIds $channelIds -ProgrammeKeys $programmeKeys
}
Write-Host "Removed $removedStrongChannels Strong channel entries and $removedStrongProgrammes Strong programmes covered by WebGrab."

$settings = New-Object System.Xml.XmlWriterSettings
$settings.Encoding = $encoding
$settings.Indent = $false
$settings.OmitXmlDeclaration = $false
$tempOutput = Join-Path $outputDirectory ("EPG.xml." + [Guid]::NewGuid().ToString("N") + ".tmp")

try {
	$writer = [System.Xml.XmlWriter]::Create($tempOutput, $settings)
	try {
		$outputDocument.Save($writer)
	}
	finally {
		$writer.Dispose()
	}

	Move-Item -LiteralPath $tempOutput -Destination $EPG -Force
}
catch {
	Remove-Item -LiteralPath $tempOutput -Force -ErrorAction SilentlyContinue
	throw
}

Write-Host "Combined EPG written to $EPG; kept $($channelIds.Count) unique channels and $($programmeKeys.Count) unique programmes."